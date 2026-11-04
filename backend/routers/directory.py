"""通讯录 /api/v1/directory — the colleagues a person can hand work to.

Used by every "交给谁" picker (部门流转 / 工单 / 问题监控 / 合规提问): active accounts, filtered by role,
searchable by name; workers and clients stay out of the list unless a page asks for them.
Only internal staff may read it (a worker or a client account gets 403)."""
from __future__ import annotations

from typing import Iterable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User

router = APIRouter(prefix="/api/v1/directory", tags=["directory"])

# The one backend role → Chinese label map; mirrors ROLE_META in frontend/src/pages/admin/shared.js.
ROLE_LABELS = {
    "admin": "管理员", "hr": "人事", "fin": "财务", "mgr": "运营经理", "wh": "仓库管理", "sup": "劳务供应商",
    "worker": "工人", "client": "甲方（仓库方）", "chair": "集团董事长", "ceo": "CEO",
    "operations_director": "运营总监", "regional_manager": "区域经理", "warehouse_manager": "驻仓经理",
    "team_leader": "驻仓组长", "office_admin": "行政",
}
EXCLUDED_ROLES = {"worker", "client"}
OUTSIDE_ROLES = EXCLUDED_ROLES | {"sup"}          # may not read the staff directory at all
DISPATCH_ROLES = {"admin", "hr", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
MAX_ROWS = 500


def role_label(role: Optional[str]) -> str:
    return ROLE_LABELS.get(role or "", role or "")


def person_dict(u: User) -> dict:
    return {"username": u.username, "display_name": u.display_name or u.username, "role": u.role,
            "role_label": role_label(u.role), "bound_warehouse": u.bound_warehouse}


def clean_usernames(values: Optional[Iterable[str]], limit: int) -> list[str]:
    """Trim, drop blanks and duplicates (order kept); more than `limit` names is a 422."""
    out: list[str] = []
    for v in values or []:
        name = (v or "").strip()
        if name and name not in out:
            out.append(name)
    if len(out) > limit:
        raise HTTPException(422, f"最多指定 {limit} 位处理人")
    return out


def load_people(db: Session, usernames: Iterable[str], roles: Optional[set[str]] = None,
                role_hint: Optional[str] = None) -> list[User]:
    """The active accounts behind a list of usernames, in the given order.
    Every name must exist and be active; with `roles`, every person must hold one of them (422 otherwise)."""
    names = [n for n in usernames]
    if not names:
        return []
    rows = {u.username: u for u in db.scalars(select(User).where(User.username.in_(names))).all()}
    people = []
    for name in names:
        person = rows.get(name)
        if person is None or not person.is_active:
            raise HTTPException(422, f"处理人 {name} 不存在或已停用")
        if roles and person.role not in roles:
            who = person.display_name or person.username
            raise HTTPException(422, f"下一步由{role_hint or '、'.join(role_label(r) for r in sorted(roles))}处理，{who} 不是该部门的人")
        people.append(person)
    return people


@router.get("/users")
def list_users(roles: Optional[str] = Query(None, max_length=400), q: Optional[str] = Query(None, max_length=100),
               include_workers: int = Query(0, ge=0, le=1),
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Active colleagues to pick from: ?roles=a,b narrows by role, ?q= searches name / username,
    workers and clients only with include_workers=1. Ordered by name, at most 500."""
    if user.role in OUTSIDE_ROLES:
        raise HTTPException(403, "当前账号不能查看同事通讯录")
    if include_workers and user.role not in DISPATCH_ROLES:
        include_workers = 0
    stmt = select(User).where(User.is_active.is_(True))
    wanted = [r.strip() for r in (roles or "").split(",") if r.strip()]
    if wanted:
        stmt = stmt.where(User.role.in_(wanted))
    if not include_workers:
        stmt = stmt.where(User.role.not_in(EXCLUDED_ROLES))
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.display_name.ilike(like), User.username.ilike(like)))
    rows = db.scalars(stmt.order_by(User.display_name.asc(), User.username.asc()).limit(MAX_ROWS)).all()
    return [person_dict(u) for u in rows]
