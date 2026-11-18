"""组织层级 metadata for the pages (services/org.py): the regions, the tiers and which role belongs to which tier; the
部门主数据 (services/departments.py): the department tree, kept by 管理员 / 董事长 / CEO / 人事; and 部门兼任
(services/acting.py): appointments to work for another department in one department function."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.org_structure import Department, DepartmentAssignment, Position
from backend.models.user import User
from backend.services import acting
from backend.services import departments as dept
from backend.services import org
from backend.services import positions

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
            "head_role": row.head_role or "", "co_head_role": row.co_head_role or "",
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
                                 "head_user_id": r.head_user_id, "co_head_user_id": r.co_head_user_id,
                                 "head_role": r.head_role or "", "co_head_role": r.co_head_role or ""}
                                for r, depth in dept.ordered(db)],
            "tiers": {t: org.TIER_LABELS[t] for t in org.TIERS},
            "role_tiers": org.ROLE_TIER, "site_types": org.SITE_TYPES, "places": org.PLACE_LABELS,
            "exempt_roles": sorted(org.EXEMPT_ROLES), "my_tier": org.tier_of_role(user.role),
            "position_roles": [[list(words), role] for words, role in org.POSITION_ROLES],
            "positions": [{"id": p.id, "name": p.name, "name_de": p.name_de or "", "role": p.role or "", "tier": p.tier}
                          for p in positions.ordered(db)],
            "head_roles": list(dept.HEAD_ROLES)}


def _editor(user: User) -> None:
    if user.role not in dept.EDITOR_ROLES:
        raise HTTPException(403, "只有管理员、董事长、CEO 和人事可以维护部门")


def _heads_changed_by(user: User, before: tuple, row: Department) -> None:
    """Heads (and the role they should hold) decide cross-department reads, appoint 兼任 and can raise an account's
    role: only 管理员 / 董事长 / CEO set them (人事 keeps the names and the tree)."""
    now = (row.head_user_id, row.co_head_user_id, row.head_role or "", row.co_head_role or "")
    if now != tuple(before) and user.role not in acting.APPOINTER_ROLES:
        raise HTTPException(403, "部门负责人只能由管理员、董事长或 CEO 指定")


def _after_role_sync(db: Session, notices: list[dict]) -> None:
    """An account whose role a head appointment raised loses WMS access its new role does not have (as in 用户管理)."""
    if any(n["changed"] for n in notices):
        from backend.services.wms_sso import revoke_lost
        for n in notices:
            if n["changed"] and n.get("user_id"):
                account = db.get(User, n["user_id"])
                if account is not None:
                    revoke_lost(db, account)


@router.get("/departments")
def list_departments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The organisation chart is company-internal public (decision doc 6): every internal account may read it."""
    if user.role in EXTERNAL_ROLES:
        raise HTTPException(403, "Forbidden")
    can_edit = user.role in dept.EDITOR_ROLES
    # 兼任 on the chart (dotted): who, in which function, until when — the reason stays in the appointment list
    current = [acting.out(db, row) for row in db.scalars(select(DepartmentAssignment).where(
        DepartmentAssignment.ended_at.is_(None))).all() if acting.is_current(row)]
    return {"departments": _tree(db), "can_edit": can_edit, "can_set_heads": user.role in acting.APPOINTER_ROLES,
            "head_roles": list(dept.HEAD_ROLES),
            "unlisted": dept.unlisted(db) if can_edit else [],
            "assignments": [{k: row[k] for k in ("id", "user_id", "display_name", "employee_id", "department_id", "role",
                                                 "end_date")} for row in current],
            "can_appoint": [x.id for x in db.scalars(select(Department)).all() if acting.may_appoint(db, user, x)]}


@router.post("/departments")
def create_department(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    row = dept.apply(db, None, body)
    _heads_changed_by(user, (None, None, "", ""), row)
    notices = dept.sync_head_roles(db, row, {}, user)
    dept.audit(db, user, "department.create", row.id, {"name": row.name, "parent_id": row.parent_id,
                                                        "head_user_id": row.head_user_id, "co_head_user_id": row.co_head_user_id})
    db.commit()
    _after_role_sync(db, notices)
    return {"id": row.id, "name": row.name, "role_changes": notices}


@router.put("/departments/{department_id}")
def update_department(department_id: int, body: dict = Body(...), user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """A new name is written onto every employee record carrying the old one (the name is the key)."""
    _editor(user)
    row = db.scalar(select(Department).where(Department.id == department_id).with_for_update())
    if row is None:
        raise HTTPException(404, "部门不存在")
    fields = ("name", "parent_id", "head_user_id", "co_head_user_id", "head_role", "co_head_role", "sort_order")
    before = {k: getattr(row, k) for k in fields}
    before["head_role"], before["co_head_role"] = before["head_role"] or "", before["co_head_role"] or ""
    dept.apply(db, row, body)
    _heads_changed_by(user, (before["head_user_id"], before["co_head_user_id"], before["head_role"], before["co_head_role"]), row)
    notices = dept.sync_head_roles(db, row, before, user)
    moved = dept.rename_records(db, before["name"], row.name)
    after = {k: getattr(row, k) for k in fields}
    after["head_role"], after["co_head_role"] = after["head_role"] or "", after["co_head_role"] or ""
    changes = {k: [before[k], after[k]] for k in before if before[k] != after[k]}
    if changes:
        dept.audit(db, user, "department.update", row.id, {"changes": changes, "employees_renamed": moved,
                                                           "role_changes": notices})
    db.commit()
    _after_role_sync(db, notices)
    return {"id": row.id, "name": row.name, "employees_renamed": moved, "role_changes": notices}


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
    if db.scalar(select(DepartmentAssignment.id).where(DepartmentAssignment.department_id == row.id).limit(1)):
        raise HTTPException(400, "这个部门有兼任记录（留痕），不能删除；可以改名或移到别的上级下面")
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


# ── 部门兼任 ──

@router.get("/assignments")
def list_assignments(include_ended: int = Query(0, ge=0, le=1), user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """Editors (管理员 / 董事长 / CEO / 人事) see every appointment; a department's effective head those of the
    departments they lead; everyone their own."""
    if user.role in EXTERNAL_ROLES:
        raise HTTPException(403, "Forbidden")
    stmt = select(DepartmentAssignment).order_by(DepartmentAssignment.end_date.desc(), DepartmentAssignment.id.desc())
    if not include_ended:
        stmt = stmt.where(DepartmentAssignment.ended_at.is_(None))
    rows = db.scalars(stmt).all()
    if user.role not in dept.EDITOR_ROLES and user.role not in acting.APPOINTER_ROLES:
        led = {x.id for x in db.scalars(select(Department)).all() if user.id in dept.effective_heads(db, x.name)}
        rows = [r for r in rows if r.user_id == user.id or r.department_id in led]
    today_rows = [acting.out(db, r) for r in rows]
    if not include_ended:
        today_rows = [r for r in today_rows if r["current"] or r["start_date"] > acting.business_date().isoformat()]
    return today_rows


@router.post("/assignments")
def create_assignment(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """管理员 / 董事长 / CEO, or the effective head of the department. 人事 + 财务 on one person only by 管理员 /
    董事长 / CEO, with a reason (marked in the record)."""
    row = acting.appoint(db, user, body)
    result = acting.out(db, row)
    dept.audit(db, user, "department_assignment.create", row.id,
               {k: result[k] for k in ("username", "department", "role", "start_date", "end_date", "reason", "incompatible")})
    db.commit()
    return result


@router.post("/assignments/{assignment_id}/end")
def end_assignment(assignment_id: int, body: dict = Body(default={}), user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Ends at once (the appointee works in their own role from the next request)."""
    row = db.scalar(select(DepartmentAssignment).where(DepartmentAssignment.id == assignment_id).with_for_update())
    if row is None:
        raise HTTPException(404, "兼任不存在")
    if row.ended_at is not None:
        raise HTTPException(400, "这项兼任已经结束")
    if not acting.may_end(db, user, row):
        raise HTTPException(403, "只有任命人、本人、管理员、董事长、CEO 或部门负责人可以结束兼任")
    reason = str((body or {}).get("reason") or "").strip()[:300] or None
    row.ended_at, row.ended_by_user_id, row.end_reason = datetime.utcnow(), user.id, reason
    dept.audit(db, user, "department_assignment.end", row.id, {"reason": reason})
    db.commit()
    return acting.out(db, row)


# ── 职位表 (docs/花名册主数据与出入口.md, decision A) ──

def _position_editor(user: User) -> None:
    if user.role not in positions.EDITOR_ROLES:
        raise HTTPException(403, "只有管理员、董事长、CEO 和人事可以维护职位表")


@router.get("/positions")
def list_positions(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role in EXTERNAL_ROLES:
        raise HTTPException(403, "Forbidden")
    can_edit = user.role in positions.EDITOR_ROLES
    return {"positions": [{"id": p.id, "name": p.name, "name_de": p.name_de or "", "role": p.role or "", "tier": p.tier,
                           "sort_order": p.sort_order,
                           "members": positions.members(db, p.name)} for p in positions.ordered(db)],
            "can_edit": can_edit, "can_set_roles": user.role in positions.ROLE_SETTERS,
            "roles": list(positions.POSITION_ROLES), "unlisted": positions.unlisted(db) if can_edit else []}


@router.post("/positions")
def create_position(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _position_editor(user)
    row = positions.apply(db, None, body, user)
    positions.audit(db, user, "position.create", row.id, {"name": row.name, "role": row.role, "tier": row.tier})
    db.commit()
    return {"id": row.id, "name": row.name}


@router.put("/positions/{position_id}")
def update_position(position_id: int, body: dict = Body(...), user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """A new name is written onto every personnel record carrying the old one. A changed role applies to accounts
    filed from now on; existing accounts are shown as differing in 用户管理 (one click to apply)."""
    _position_editor(user)
    row = db.scalar(select(Position).where(Position.id == position_id).with_for_update())
    if row is None:
        raise HTTPException(404, "职位不存在")
    before = {"name": row.name, "name_de": row.name_de, "role": row.role, "tier": row.tier, "sort_order": row.sort_order}
    positions.apply(db, row, body, user)
    moved = positions.rename_records(db, before["name"], row.name)
    after = {"name": row.name, "name_de": row.name_de, "role": row.role, "tier": row.tier, "sort_order": row.sort_order}
    changes = {k: [before[k], after[k]] for k in before if before[k] != after[k]}
    if changes:
        positions.audit(db, user, "position.update", row.id, {"changes": changes, "employees_renamed": moved})
    db.commit()
    return {"id": row.id, "name": row.name, "employees_renamed": moved}


@router.delete("/positions/{position_id}")
def delete_position(position_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _position_editor(user)
    row = db.get(Position, position_id)
    if row is None:
        raise HTTPException(404, "职位不存在")
    count = positions.members(db, row.name)
    if count:
        raise HTTPException(400, f"还有 {count} 名在职员工是这个职位，先给他们换职位")
    positions.audit(db, user, "position.delete", row.id, {"name": row.name})
    db.delete(row)
    db.commit()
    return {"deleted": position_id}


@router.post("/positions/merge")
def merge_positions(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A position typed before the list (or another spelling) → a listed position, on every record carrying it."""
    _position_editor(user)
    source = str(body.get("from") or "").strip()
    target = db.get(Position, body.get("to_id")) if body.get("to_id") else None
    if not source or target is None:
        raise HTTPException(400, "请选择要归并的旧写法和目标职位")
    if positions.by_name(db, source) is not None:
        raise HTTPException(400, f"「{source}」是职位表里的职位，请用改名或删除")
    moved = positions.rename_records(db, source, target.name)
    if not moved:
        raise HTTPException(404, f"没有员工的职位写的是「{source}」")
    positions.audit(db, user, "position.merge", target.id, {"from": source, "to": target.name, "employees": moved})
    db.commit()
    return {"to": target.name, "employees": moved}


# ── 账号角色确认 (decision B: an office role from the roster or the org chart is confirmed by 管理员 / 董事长) ──

@router.get("/role-requests")
def list_role_requests(include_done: int = Query(0, ge=0, le=1), user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """管理员 / 董事长 confirm; 人事 and CEO see what waits (they file these by editing the roster / org chart)."""
    from backend.models.org_structure import RoleChangeRequest
    from backend.services import role_sync
    if user.role not in role_sync.CONFIRMERS | {"hr", "ceo"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(RoleChangeRequest).order_by(RoleChangeRequest.created_at.desc())
    if not include_done:
        stmt = stmt.where(RoleChangeRequest.status == "pending")
    return {"requests": [role_sync.out(db, r) for r in db.scalars(stmt.limit(200)).all()],
            "can_confirm": user.role in role_sync.CONFIRMERS}


@router.post("/role-requests/{request_id}/{decision}")
def decide_role_request(request_id: int, decision: str, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    from backend.services import role_sync
    if decision not in ("approve", "reject"):
        raise HTTPException(404, "Not found")
    row = role_sync.decide(db, request_id, decision == "approve", user)
    db.commit()
    if decision == "approve":
        from backend.services.wms_sso import revoke_lost
        account = db.get(User, row.user_id)
        if account is not None:
            revoke_lost(db, account)   # a lower role loses WMS access at once (as in 用户管理)
    return role_sync.out(db, row)
