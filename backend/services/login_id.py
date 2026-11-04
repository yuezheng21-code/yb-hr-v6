"""登录名 (2026-11-04): workers must get in fast on a phone keyboard.

· A username is made of letters and digits only (3–30, stored in lower case): no spaces, dashes, underscores or dots, which
  need the symbol keyboard. Upper or lower case does not matter when logging in (a phone capitalises the first letter).
· Login takes the username, the 工号 or an e-mail address:
  – the 工号 typed as on the badge, in any case, with or without its dashes, full-width too (YB-2026-012, yb2026012,
    ＹＢ－２０２６－０１２) — decided 2026-11-04 (docs/工号与人员管理底层逻辑.md 2.4); it is a login name like the
    username, never a credential: the password is still required;
  – the account's e-mail (用户管理), else the e-mail on the employee record (员工档案). An e-mail on more than one
    active person signs nobody in, so one e-mail belongs to one person (check_employee_email / check_account_email).
  A username wins over a 工号 that reads the same.
· An account HR does not name is named after the person (Anna Müller → annamueller; no Latin letters → emp{id}).

Usernames made before this rule keep working as they are."""
from __future__ import annotations

import re
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.user import User

USERNAME_RE = re.compile(r"[a-z0-9]{3,30}")
USERNAME_RULE = "用户名只能用英文字母和数字（3–30 位），不要空格、横线、下划线、点这类符号；登录时不分大小写"


def clean_username(value: Optional[str]) -> str:
    """The username as stored (lower case), or 422 naming the rule."""
    name = (value or "").strip().lower()
    if not USERNAME_RE.fullmatch(name):
        raise HTTPException(422, USERNAME_RULE)
    return name


def username_taken(db: Session, name: str, except_id: Optional[int] = None) -> bool:
    stmt = select(User.id).where(func.lower(User.username) == name.lower())
    if except_id is not None:
        stmt = stmt.where(User.id != except_id)
    return db.scalar(stmt.limit(1)) is not None


_TRANSLIT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "æ": "ae", "ø": "oe", "œ": "oe", "ł": "l", "đ": "d",
                           "ı": "i"})


def from_name(name: Optional[str]) -> str:
    """Anna Müller → annamueller; Şükrü Çelik → suekruecelik… (letters and digits only, lower case, at most 26)."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", (name or "").lower().translate(_TRANSLIT))
    return re.sub(r"[^a-z0-9]", "", plain.encode("ascii", "ignore").decode())[:26]


def default_username(db: Session, employee) -> str:
    """The person's name in plain letters; taken → with a number after it (annamueller2, …); too short → emp{id}."""
    base = from_name(getattr(employee, "name", None))
    if len(base) < 3:
        base = f"emp{employee.id}"
    if not username_taken(db, base):
        return base
    for n in range(2, 10000):
        candidate = f"{base}{n}"
        if not username_taken(db, candidate):
            return candidate
    raise HTTPException(409, "没有找到空闲的用户名，请手工填一个（字母和数字）")


def check_employee_email(db: Session, email: Optional[str], employee=None) -> None:
    """An e-mail put on an employee record logs that person in, so it may not be another active person's: not on another
    active employee record, not on an active account other than this employee's own. 409 naming the rule."""
    low = (email or "").strip().lower()
    if not low:
        return
    own_id, user_id = getattr(employee, "id", None), getattr(employee, "user_id", None)
    other_employee = select(Employee.id).where(func.lower(Employee.email) == low, Employee.status == "active")
    if own_id is not None:
        other_employee = other_employee.where(Employee.id != own_id)
    other_account = select(User.id).where(func.lower(User.email) == low, User.is_active.is_(True))
    if user_id is not None:
        other_account = other_account.where(User.id != user_id)
    if db.scalar(other_employee.limit(1)) is not None or db.scalar(other_account.limit(1)) is not None:
        raise HTTPException(409, "这个邮箱已经填在别的员工或账号上了：邮箱可以用来登录，两个人不能用同一个邮箱")


def check_account_email(db: Session, email: Optional[str], user_id: Optional[int] = None) -> None:
    """用户管理: an account's e-mail may not be on another person's active employee record (409); other accounts are
    checked by the caller as before."""
    low = (email or "").strip().lower()
    if not low:
        return
    stmt = select(Employee.id).where(func.lower(Employee.email) == low, Employee.status == "active")
    if user_id is not None:
        stmt = stmt.where((Employee.user_id.is_(None)) | (Employee.user_id != user_id))
    if db.scalar(stmt.limit(1)) is not None:
        raise HTTPException(409, "这个邮箱已经填在别的员工档案上了：邮箱可以用来登录，两个人不能用同一个邮箱")


def _one(users) -> Optional[User]:
    unique = {u.id: u for u in users}
    return next(iter(unique.values())) if len(unique) == 1 else None


def find_account(db: Session, identifier: Optional[str]) -> Optional[User]:
    """The account this login name means: an e-mail (account, else employee record), the username in any case, or the
    工号 (with or without dashes). None when unknown or ambiguous."""
    ident = (identifier or "").strip()
    if not ident:
        return None
    low = ident.lower()
    if "@" in low:
        active = db.scalars(select(User).where(func.lower(User.email) == low, User.is_active.is_(True))).all()
        if active:
            return _one(active)
        on_record = db.scalars(select(User).join(Employee, Employee.user_id == User.id).where(
            func.lower(Employee.email) == low, User.is_active.is_(True))).all()
        if on_record:
            return _one(on_record)
        # no e-mail matched at all: a username made before the rule may contain '@' — it keeps working
    users = db.scalars(select(User).where(func.lower(User.username) == low)).all()
    exact = [u for u in users if u.username == ident]
    if exact:
        return exact[0]
    if users:
        return _one(users)   # two old accounts that differ only in case: ambiguous
    return by_emp_no(db, ident)


def by_emp_no(db: Session, typed: str) -> Optional[User]:
    """The active account of the employee record with this 工号 (normalised: full-width, spaces, dash variants, case),
    else the one whose 工号 reads the same without its dashes (YB2026012 for YB-2026-012). None when unknown or when
    two active accounts match."""
    from backend.services.emp_no import normalize_emp_no
    number = normalize_emp_no(typed)
    if not number:
        return None
    linked = select(User).join(Employee, Employee.user_id == User.id).where(User.is_active.is_(True))
    found = db.scalars(linked.where(Employee.emp_no == number)).all()
    if not found:
        bare = number.replace("-", "")
        if not bare:
            return None
        found = db.scalars(linked.where(func.replace(func.upper(Employee.emp_no), "-", "") == bare)).all()
    return _one(found)
