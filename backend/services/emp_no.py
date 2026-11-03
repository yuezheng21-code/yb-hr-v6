"""
渊博579 HR V7 — 工号规范化（实施总计划 0.12；docs/工号与人员管理底层逻辑.md 2.2 / 2.3）

一个公共函数 normalize_emp_no，HR 所有收工号的入口都先过它（WMS 侧在 2.1 / 2.2 放同一份，用同一组测试数据）：
  1. Unicode NFKC：中文输入法打出来的全角「ＹＢ－２０２６－０１２」变成半角；
  2. 去掉首尾和中间所有空白（含不间断空格、零宽字符）；
  3. 各种横线（‐ ‑ ‒ – — ― − － 等）统一成 `-`；
  4. 转大写。
新格式（`P` + 6 位顺序号 + 1 位校验位，B 2.2，ISO 7064 MOD 11,10）另外检查校验位：不对就判为认不出
（emp_no_problem）。老格式（YB-YYYY-NNN、种子里的 EMP-…、TEST-…）不检查校验位。

规范化只用来认人和拼新的防重键；防重时同时比对收到的原样字符串拼的旧键（ops_ingest.duplicate_keys），已入账记录的
防重键永远不变（B H35）。

employees.emp_no 的写法清单（unnormalized_employee_numbers）只读：HR 逐条只改写法、不换号；清单清空以后再用
`python -m backend.services.emp_no add-check` 加 CHECK 约束（大写、不含空白）。不会自动加。
"""
from __future__ import annotations

import re
import sys
import unicodedata
from typing import Any, Optional

# hyphen / dash variants → '-' (NFKC already maps the full-width hyphen-minus U+FF0D and the small ones to '-')
DASHES = re.compile("[‐‑‒–—―⁃−⸺⸻﹘﹣－˗֊᠆]")
# every whitespace character, plus the invisible ones str.isspace() does not cover (zero-width space / joiners, BOM)
SPACES = re.compile(r"[\s​‌‍⁠﻿­]+")
# the new format (B 2.2): P + 6-digit sequence (100001 … 999999, no leading zero) + 1 check digit
NEW_FORMAT = re.compile(r"^P([1-9]\d{5})(\d)$")
FIRST_SEQUENCE = 100001
MAX_LENGTH = 80   # operation_logs.emp_no / emp_no_raw, WMS String(80)

CHECK_NAME = "ck_employees_emp_no_normalized"


def normalize_emp_no(value: Any) -> Optional[str]:
    """The normalised employee number (NFKC, no whitespace, dashes → '-', upper case), or None for an empty value."""
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value))
    text = SPACES.sub("", text)
    text = DASHES.sub("-", text)
    text = text.upper()
    return text or None


def check_digit(digits: str) -> int:
    """ISO 7064 MOD 11,10 check digit of a digit string (the algorithm of the German Steuer-ID, digits only)."""
    p = 10
    for ch in digits:
        s = (int(ch) + p) % 10
        if s == 0:
            s = 10
        p = (2 * s) % 11
    return (11 - p) % 10


def new_format_emp_no(sequence: int) -> str:
    """P + sequence + check digit (the first one is P1000019; 100000 is never issued)."""
    if not FIRST_SEQUENCE <= int(sequence) <= 999999:
        raise ValueError("新格式工号的顺序号必须在 100001 到 999999 之间")
    digits = f"{int(sequence):06d}"
    return f"P{digits}{check_digit(digits)}"


def is_new_format(normalized: Optional[str]) -> bool:
    """Does the (normalised) number look like the new format P + 7 digits."""
    return bool(normalized) and re.fullmatch(r"P\d{7}", normalized or "") is not None


def emp_no_problem(normalized: Optional[str]) -> Optional[str]:
    """Why a normalised number can never be anyone's (Chinese, for match_issue), or None. Only the new format has a
    check digit; an old-format number is never refused here (B 2.3 rule 5)."""
    if not normalized:
        return None
    if len(normalized) > MAX_LENGTH:
        return f"工号超过 {MAX_LENGTH} 个字符"
    if not is_new_format(normalized):
        return None
    m = NEW_FORMAT.match(normalized)
    if m is None or int(m.group(1)) < FIRST_SEQUENCE:
        return "工号格式不对（新格式的顺序号从 100001 开始）"
    if check_digit(m.group(1)) != int(m.group(2)):
        return "工号校验位不对"
    return None


def normalize_name(value: Any) -> str:
    """A person's name for comparing (candidate suggestions, the alias-must-not-be-a-name rule): NFKC, case-folded,
    inner whitespace collapsed to one space. Never used to match a record to a person on its own."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.casefold().split())


# ── employees.emp_no: read-only spelling list and the CHECK constraint (B 2.3 数据库约束) ─────────────────────────────

def unnormalized_employee_numbers(db) -> list[dict]:
    """Employees whose emp_no differs from its normalised form. HR fixes the spelling only (same number); ``conflict``
    names another employee whose number has the same normalised form (then it is not only spelling: two records for
    one number — resolve by hand, e.g. a merge). Read-only."""
    from sqlalchemy import select
    from backend.models.employee import Employee
    rows = db.execute(select(Employee.id, Employee.emp_no, Employee.name, Employee.status).order_by(Employee.emp_no)).all()
    by_normalized: dict[str, list[int]] = {}
    for emp_id, number, _, _ in rows:
        by_normalized.setdefault(normalize_emp_no(number) or "", []).append(emp_id)
    out = []
    for emp_id, number, name, status in rows:
        normalized = normalize_emp_no(number) or ""
        if (number or "") == normalized:
            continue
        others = [i for i in by_normalized.get(normalized, []) if i != emp_id]
        out.append({"employee_id": emp_id, "emp_no": number, "normalized": normalized, "name": name, "status": status,
                    "conflict_employee_ids": others,
                    "action": ("另一份档案已经用这个写法，不是只改写法：请人工核对（可能要合并）" if others
                               else f"把写法改成 {normalized}（同一个号，只改写法）")})
    return out


def wms_roster_block(db, employee) -> Optional[str]:
    """B2-I7, until plan 2.3 sends the employee id in the roster: why the spelling of this employee's number must not be
    rewritten now (Chinese, for a 409), or None. The WMS keeps a roster account by warehouse + emp_no when the roster
    entry has no HR user id (wms/ext/hrsync.apply_roster): a new spelling there creates a second worker account, switches
    the old one off, and the tasks assigned to the old spelling are left without a worker. So: refused while the
    employee is active, has no active HR login (the roster then carries no hr_user_id), the roster has been switched on
    (now, or once before: its accounts stay when it is switched off), and today's roster of an active WMS instance lists
    the person (services/sites.sites_on, or a planned / active placement on an active / paused package there — the rule of
    the qualification snapshot)."""
    from sqlalchemy import or_, select
    from backend.models.domain import WorkAssignment, WorkPackage
    from backend.models.user import User
    from backend.models.wms_link import WmsInstance
    from backend.services import wms_downlink as downlink
    from backend.services.access import business_date
    from backend.services.sites import sites_on
    if employee is None or (employee.status or "") != "active":
        return None
    if employee.user_id and db.scalar(select(User.id).where(User.id == employee.user_id, User.is_active.is_(True))) is not None:
        return None   # the roster carries hr_user_id: the WMS adopts the account by it
    confirmation, _ = downlink._setting_json(db, downlink.ROSTER_CONFIRMATION_KEY)
    if not downlink.roster_enabled(db) and not confirmation:
        return None   # the roster was never sent: no roster accounts in any WMS
    instances: dict[str, str] = {}
    for code, name in db.execute(select(WmsInstance.warehouse_code, WmsInstance.name).where(WmsInstance.active.is_(True))).all():
        if (code or "").strip():
            instances.setdefault(code.strip().upper(), name)
    if not instances:
        return None
    day = business_date()
    codes = {c.strip().upper() for c in sites_on(db, employee, day) if c}
    for code, in db.execute(select(WorkPackage.warehouse_code).join(WorkAssignment, WorkAssignment.work_package_id == WorkPackage.id)
                            .where(WorkAssignment.employee_id == employee.id, WorkAssignment.status.in_(("planned", "active")),
                                   WorkAssignment.effective_from <= day,
                                   or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day),
                                   WorkPackage.status.in_(("active", "paused")))).all():
        if code:
            codes.add(code.strip().upper())
    sites = sorted(codes & set(instances))
    if not sites:
        return None
    return (f"这位员工在客户仓 WMS（{'、'.join(sites)}）有按人员名单建的账号，又没有关联的 HR 登录账号：WMS 按工号认这个账号，"
            "现在改写法，WMS 会按新写法另建一个账号、停掉旧账号，派给旧账号的任务就没人接了。"
            "请先给他开 HR 登录账号（名单会带上 HR 账号，WMS 按它接管原来的账号）再改；或者等 2.3 名单带上员工 ID 以后再改")


def check_constraint_sql(dialect: str) -> list[str]:
    """The statements that add the CHECK (upper case, no whitespace). PostgreSQL: a real CHECK constraint; SQLite cannot
    add a constraint to an existing table, so two BEFORE triggers that refuse the row the same way."""
    if dialect == "postgresql":
        return [f"ALTER TABLE employees ADD CONSTRAINT {CHECK_NAME} "
                "CHECK (emp_no = upper(emp_no) AND emp_no !~ '[[:space:]]')"]
    if dialect == "sqlite":
        bad = ("NEW.emp_no <> upper(NEW.emp_no) OR NEW.emp_no <> replace(replace(replace(replace(NEW.emp_no, ' ', ''), "
               "char(9), ''), char(10), ''), char(13), '')")
        return [f"CREATE TRIGGER IF NOT EXISTS {CHECK_NAME}_{when} BEFORE {event} ON employees WHEN {bad} "
                f"BEGIN SELECT RAISE(ABORT, '{CHECK_NAME}: 工号必须大写、不含空白'); END"
                for when, event in (("ins", "INSERT"), ("upd", "UPDATE OF emp_no"))]
    raise ValueError(f"不支持的数据库：{dialect}")


def check_constraint_installed(conn) -> bool:
    from sqlalchemy import text
    if conn.dialect.name == "postgresql":
        return conn.execute(text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": CHECK_NAME}).first() is not None
    return conn.execute(text("SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = :n"),
                        {"n": f"{CHECK_NAME}_ins"}).first() is not None


def add_check_constraint(conn) -> bool:
    """Add the CHECK — only when the spelling list is empty (RuntimeError otherwise, in Chinese). Never called on its
    own: an operator runs it (`python -m backend.services.emp_no add-check`) once HR has worked the list down. True when
    it added it, False when it was there already."""
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    if check_constraint_installed(conn):
        return False
    pending = unnormalized_employee_numbers(Session(bind=conn))
    if pending:
        raise RuntimeError(f"还有 {len(pending)} 个工号的写法不规范（例如 {pending[0]['emp_no']}），"
                           "请先在「作业记录 › 系统对接 › 工号写法清单」处理完，再加约束")
    for statement in check_constraint_sql(conn.dialect.name):
        conn.execute(text(statement))
    return True


def _main(argv: list[str]) -> int:
    """python -m backend.services.emp_no list | sql | add-check"""
    from backend.database import engine
    command = argv[1] if len(argv) > 1 else "list"
    if command == "sql":
        for statement in check_constraint_sql(engine.dialect.name):
            print(statement + ";")
        return 0
    if command == "list":
        from sqlalchemy.orm import Session
        with Session(engine) as db:
            rows = unnormalized_employee_numbers(db)
        for row in rows:
            print(f"{row['employee_id']}\t{row['emp_no']!r}\t→ {row['normalized']}\t{row['name']}\t{row['action']}")
        print(f"共 {len(rows)} 个工号写法不规范")
        return 0
    if command == "add-check":
        try:
            with engine.begin() as conn:
                added = add_check_constraint(conn)
        except RuntimeError as exc:
            print(exc)
            return 1
        print("已加上 CHECK 约束" if added else "CHECK 约束已经存在")
        return 0
    print(_main.__doc__)
    return 2


if __name__ == "__main__":   # pragma: no cover
    sys.exit(_main(sys.argv))
