"""
渊博579 HR V7 — Employees Router
"""
from __future__ import annotations
import csv
import io
import re
import secrets
from datetime import date, datetime
from typing import Optional
import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from backend.database import get_db
from backend.models.employee import Employee
from backend.models.user import User
from backend.schemas.user import clean_language
from backend.services import org
from backend.schemas.employee import EmployeeCreate, EmployeeUpdate, EmployeeOut
from backend.middleware.auth import get_current_user
from backend.services.access import (
    require_permission,
    require_employee_access,
    require_employee_assignment_scope,
    scoped_employees,
)

router = APIRouter(prefix="/api/v1/employees", tags=["employees"])

_FULL_EMPLOYEE_ROLES = {"admin", "hr"}
_FINANCE_EMPLOYEE_FIELDS = {
    "id", "emp_no", "name", "source_type", "biz_line", "department", "primary_warehouse", "org_tier_effective", "org_unit",
    "position", "grade", "settlement_type", "hourly_rate", "status", "join_date", "leave_date",
    "health_insurance", "tax_mode", "tax_id", "social_security_no", "iban", "datev_pnr",
    # F-29: the tax and bank part of the personnel data (reference for payroll questions; not exported)
    "tax_class", "tax_factor", "child_allowances", "church_tax", "bic", "account_holder", "employment_kind", "sv_person_group",
    "created_at", "updated_at",
}
_OPERATIONAL_EMPLOYEE_FIELDS = {
    "id", "emp_no", "name", "phone", "email", "source_type", "biz_line", "department", "org_tier_effective", "org_unit",
    "primary_warehouse", "secondary_warehouses", "position", "grade", "status", "languages",
    "skills", "shoe_size", "join_date", "leave_date", "created_at", "updated_at",
}
_WAREHOUSE_EMPLOYEE_FIELDS = _OPERATIONAL_EMPLOYEE_FIELDS | {"shoe_size"}
_MINIMAL_EMPLOYEE_FIELDS = {"id", "emp_no", "name", "status"}


# F-29: identifiers are shown masked in lists (the last 4 characters); the full value only in one record (the personnel file)
MASKED_IN_LISTS = ("iban", "tax_id", "social_security_no", "id_number", "permit_number")
MASK = "•••• "
# what a change of the personnel data writes into the audit log: these fields masked, the others as they are
_AUDIT_MASKED = set(MASKED_IN_LISTS) | {"bic", "account_holder", "address", "birth_date", "tax_class", "tax_factor",
                                        "child_allowances", "church_tax", "severe_disability", "permit_restriction"}


def mask(value) -> Optional[str]:
    if value in (None, ""):
        return value
    text = str(value)
    return MASK + text[-4:] if len(text) > 4 else MASK.strip()


def _mask_list_row(emp_dict: dict) -> dict:
    for field in MASKED_IN_LISTS:
        if emp_dict.get(field):
            emp_dict[field] = mask(emp_dict[field])
    return emp_dict


def _audit_value(field: str, value) -> str:
    if value in (None, ""):
        return "—"
    if field in _AUDIT_MASKED:
        return "（已填）" if field not in MASKED_IN_LISTS else mask(value)
    return str(value)[:80]


def _check_personnel_data(emp: Employee, data: dict) -> None:
    """F-29 checks that need the whole record: a masked list value sent back is not data, the Faktor goes with class 4."""
    for field in MASKED_IN_LISTS:
        if isinstance(data.get(field), str) and "•" in data[field]:
            raise HTTPException(400, "这一栏收到的是列表里打码后的值，没有保存；请在人事档案 › 个人信息里修改")
    tax_class = data.get("tax_class", emp.tax_class)
    tax_factor = data.get("tax_factor", emp.tax_factor)
    if tax_factor and tax_class != "4":
        raise HTTPException(400, "系数（Faktor）只用于税级 4；改了税级请同时清空系数")


def _audit_changes(db: Session, user: User, emp: Employee, before: dict, action: str) -> None:
    changed = [f for f, old in before.items() if old != getattr(emp, f)]
    if not changed:
        return
    from backend.models.audit_log import AuditLog
    detail = "；".join(f"{f}: {_audit_value(f, before[f])} → {_audit_value(f, getattr(emp, f))}" for f in changed)
    db.add(AuditLog(username=getattr(user, "username", None) or f"user#{getattr(user, 'id', '?')}",
                    user_display=getattr(user, "display_name", None), action=action, target_table="employees",
                    target_id=str(emp.id), detail=detail[:4000]))


def _strip_sensitive(emp_dict: dict, role: str) -> dict:
    """Keep employee profile fields to the minimum required by the caller's role."""
    if role in _FULL_EMPLOYEE_ROLES:
        return emp_dict
    if role == "fin":
        allowed = _FINANCE_EMPLOYEE_FIELDS
    elif role == "wh":
        allowed = _WAREHOUSE_EMPLOYEE_FIELDS
    elif role in {"mgr", "sup"}:
        allowed = _OPERATIONAL_EMPLOYEE_FIELDS
    else:
        allowed = _MINIMAL_EMPLOYEE_FIELDS
    for field in emp_dict:
        if field not in allowed:
            emp_dict[field] = None
    return emp_dict


_EXPORT_FIELDS_BY_ROLE = {
    "admin": [
        "emp_no", "name", "phone", "email", "address", "shoe_size", "nationality", "gender",
        "birth_date", "id_type", "id_number", "biz_line", "primary_warehouse", "secondary_warehouses",
        "position", "grade", "settlement_type", "hourly_rate", "status", "source_type", "join_date",
        "leave_date", "department", "health_insurance", "whatsapp", "wechat", "tax_mode", "notes",
        "tax_id", "social_security_no", "iban", "datev_pnr",
    ],
    "hr": [
        "emp_no", "name", "phone", "email", "address", "shoe_size", "nationality", "gender",
        "birth_date", "id_type", "id_number", "biz_line", "primary_warehouse", "secondary_warehouses",
        "position", "grade", "settlement_type", "hourly_rate", "status", "source_type", "join_date",
        "leave_date", "department", "health_insurance", "whatsapp", "wechat", "tax_mode", "notes",
        "tax_id", "social_security_no", "iban", "datev_pnr",
    ],
    "fin": [
        "emp_no", "name", "source_type", "biz_line", "department", "primary_warehouse", "position",
        "grade", "settlement_type", "hourly_rate", "status", "join_date", "leave_date",
        "health_insurance", "tax_mode", "tax_id", "social_security_no", "iban", "datev_pnr",
    ],
    "mgr": [
        "emp_no", "name", "phone", "email", "biz_line", "primary_warehouse", "secondary_warehouses",
        "position", "grade", "status", "source_type", "shoe_size",
    ],
    "wh": [
        "emp_no", "name", "phone", "email", "primary_warehouse", "secondary_warehouses",
        "position", "grade", "status", "source_type", "shoe_size",
    ],
    "sup": [
        "emp_no", "name", "phone", "email", "biz_line", "primary_warehouse", "secondary_warehouses",
        "position", "grade", "status", "source_type", "shoe_size",
    ],
}


# ── employee numbers (实施总计划 0.11) ─────────────────────────────────────────
# Drawn from a counter per series (models/employee.NumberCounter), one series per prefix YB-{year}-, the year of the
# business day (Europe/Berlin: a record filed at 00:30 on 1 January belongs to the new year). The format stays
# YB-YYYY-NNN (at least three digits) until the new format of plan item 2.9.
EMP_NO_ATTEMPTS = 3        # a unique violation (counter started twice at once, number taken outside the counter): retry
EMP_NO_MAX_SKIPS = 1000    # numbers already taken above the counter (e.g. imported records) are skipped, not reissued


def _emp_no_series(day: Optional[date] = None) -> str:
    from backend.services.access import business_date
    return f"YB-{(day or business_date()).year}-"


def _highest_in_series(db: Session, prefix: str) -> int:
    """The highest number in use in the series, compared as a number (YB-2026-1000 > YB-2026-999)."""
    best = 0
    for no in db.scalars(select(Employee.emp_no).where(Employee.emp_no.like(f"{prefix}%"))).all():
        tail = (no or "")[len(prefix):]
        if tail.isdigit():
            best = max(best, int(tail))
    return best


def _draw_number(db: Session, prefix: str) -> int:
    """The next value of the series' counter. UPDATE … SET value = value + 1 is atomic and holds the counter row until
    the transaction ends (PostgreSQL row lock; SQLite has a single writer), so two people filed at once never draw the
    same value. The series' first draw creates the counter at the highest number already in use + 1 (in a savepoint:
    when two start it at once, one insert fails on the primary key and draws from the other's row)."""
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError
    from backend.models.employee import NumberCounter
    for _ in range(EMP_NO_ATTEMPTS):
        bumped = db.execute(update(NumberCounter).where(NumberCounter.name == prefix)
                            .values(value=NumberCounter.value + 1)
                            .execution_options(synchronize_session=False)).rowcount
        if not bumped:
            try:
                with db.begin_nested():
                    db.add(NumberCounter(name=prefix, value=_highest_in_series(db, prefix) + 1))
            except IntegrityError:
                continue
        return int(db.scalar(select(NumberCounter.value).where(NumberCounter.name == prefix)))
    raise HTTPException(503, "工号发号器正忙，请稍后重试")


def _next_emp_no(db: Session) -> str:
    """A free employee number of today's series (see EMP_NO_ATTEMPTS / EMP_NO_MAX_SKIPS)."""
    prefix = _emp_no_series()
    for _ in range(EMP_NO_MAX_SKIPS):
        candidate = f"{prefix}{_draw_number(db, prefix):03d}"
        if db.scalar(select(Employee.id).where(Employee.emp_no == candidate)) is None:
            return candidate
    raise HTTPException(503, "工号发号器跳过了太多已占用的号码，请联系管理员检查工号数据")


def _add_with_emp_no(db: Session, make) -> Employee:
    """Insert the record built by ``make(emp_no)`` under a freshly drawn number; a unique violation on the number
    (taken in the meantime outside the counter) draws again, at most EMP_NO_ATTEMPTS times."""
    from sqlalchemy.exc import IntegrityError
    for attempt in range(EMP_NO_ATTEMPTS):
        emp = make(_next_emp_no(db))
        try:
            with db.begin_nested():
                db.add(emp)
                db.flush()
            return emp
        except IntegrityError:
            taken = db.scalar(select(Employee.id).where(Employee.emp_no == emp.emp_no)) is not None
            if not taken or attempt == EMP_NO_ATTEMPTS - 1:
                raise HTTPException(409, "员工档案保存失败（编号或账号冲突），请重试") from None
    raise HTTPException(409, "员工档案保存失败，请重试")


def _create_employee_account(
    db: Session,
    employee: Employee,
    *,
    username: Optional[str] = None,
    initial_secret: Optional[str] = None,
    actor: Optional[User] = None,
    lang: Optional[str] = None,
) -> User:
    """Create the normal login account required for a newly filed employee. The username is HR's (letters and digits
    only), else the person's name in plain letters (services/login_id); the worker can also log in with an e-mail."""
    from backend.services.login_id import clean_username, default_username, username_taken
    if (username or "").strip():
        account_username = clean_username(username)
        if username_taken(db, account_username):
            raise HTTPException(409, f"员工账号用户名「{account_username}」已被使用")
    else:
        account_username = default_username(db, employee)
    if initial_secret is not None and initial_secret != "" and len(initial_secret) < 8:
        raise HTTPException(400, "初始密码至少 8 位")

    # When HR does not issue an initial password, create a cryptographically
    # random one. An administrator can safely set a known password later.
    initial_password = initial_secret or secrets.token_urlsafe(32)
    account = User(
        username=account_username,
        password_hash=bcrypt.hashpw(initial_password.encode(), bcrypt.gensalt()).decode(),
        display_name=employee.name,
        # a new account starts as 工人; the role of the position follows (services/role_sync.follow_position)
        role="worker",
        # the language HR chose for the person: the first messages (入职材料, 替岗) are already in it
        lang=clean_language(lang, "zh"),
        account_category="employee" if employee.status == "active" else "terminated",
        is_active=employee.status == "active",
    )
    db.add(account)
    db.flush()
    employee.user_id = account.id
    return account


def _apply_row_filter(stmt, user: User):
    return scoped_employees(stmt, user)


@router.get("")  # role-minimised EmployeeOut dicts (see _strip_sensitive)
def list_employees(
    status: Optional[str] = Query(None),
    biz_line: Optional[str] = Query(None),
    source_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=5000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "employees.read")
    stmt = select(Employee)
    stmt = _apply_row_filter(stmt, user)
    if status:
        stmt = stmt.where(Employee.status == status)
    if biz_line:
        stmt = stmt.where(Employee.biz_line == biz_line)
    if source_type:
        stmt = stmt.where(Employee.source_type == source_type)
    if q:
        q_escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        # 0.12: an employee number typed full-width, with spaces or another dash finds the same person (normalize_emp_no)
        from backend.services.emp_no import normalize_emp_no
        q_number = (normalize_emp_no(q) or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        found = Employee.name.ilike(f"%{q_escaped}%") | Employee.emp_no.ilike(f"%{q_escaped}%") | Employee.phone.ilike(f"%{q_escaped}%")
        if q_number:
            found = found | Employee.emp_no.ilike(f"%{q_number}%")
        stmt = stmt.where(found)
    emps = db.scalars(stmt.offset(skip).limit(limit)).all()
    from backend.services.org import describe
    tiers = describe(db, emps)   # 组织层级 for the org chart (按层级)
    result = []
    for emp in emps:
        d = EmployeeOut.model_validate(emp).model_dump()
        d["org_tier_effective"], d["org_unit"] = tiers.get(emp.id, (None, None))
        result.append(_mask_list_row(_strip_sensitive(d, user.role)))
    return result


@router.get("/export")
def export_employees(
    status: Optional[str] = Query(None),
    source_type: Optional[str] = Query(None),
    biz_line: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Export a role-filtered employee roster as CSV."""
    require_permission(user, "employees.export")

    stmt = select(Employee).order_by(Employee.emp_no)
    stmt = _apply_row_filter(stmt, user)
    if status:
        stmt = stmt.where(Employee.status == status)
    if source_type:
        stmt = stmt.where(Employee.source_type == source_type)
    if biz_line:
        stmt = stmt.where(Employee.biz_line == biz_line)

    employees = db.scalars(stmt).all()

    # Export only the columns approved for the caller's role.
    output = io.StringIO()
    writer = csv.writer(output)
    fields = _EXPORT_FIELDS_BY_ROLE.get(user.role, ["emp_no", "name", "status"])
    writer.writerow(fields)
    for emp in employees:
        writer.writerow([getattr(emp, field, None) for field in fields])

    csv_data = output.getvalue().encode("utf-8-sig")
    period = datetime.utcnow().strftime("%Y%m%d")
    filename = f"employees_{period}.csv"
    return StreamingResponse(
        io.BytesIO(csv_data),
        media_type="text/csv; charset=utf-8-sig",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/minimum-wage")
def current_minimum_wage(on: Optional[date] = Query(None), user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """Applicable statutory hourly minimum (used as the default rate for new employees)."""
    require_permission(user, "employees.read")
    from backend.services.access import business_date
    from backend.services.labor_law import minimum_wage_floor
    day = on or business_date()
    return {"date": day.isoformat(), "hourly_rate": minimum_wage_floor(db, day)}


# ── 0.12 工号写法清单（只读；HR 逐条只改写法、不换号）和 CHECK 约束 ─────────────────────────────────────────────────
@router.get("/emp-no-spelling")
def emp_no_spelling_list(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """employees.emp_no values that differ from their normalised form (services/emp_no). Read-only; the CHECK
    constraint (upper case, no whitespace) is added by an operator once the list is empty — never automatically."""
    if user.role not in _FULL_EMPLOYEE_ROLES:
        raise HTTPException(403, "只有人事可以查看工号写法清单")
    from backend.services import emp_no as E
    items = E.unnormalized_employee_numbers(db)
    installed = E.check_constraint_installed(db.connection())
    return {"count": len(items), "items": items, "check_constraint": {
        "name": E.CHECK_NAME, "installed": installed, "can_add": not items and not installed,
        "command": "python -m backend.services.emp_no add-check",
        "sql": {"postgresql": E.check_constraint_sql("postgresql"), "sqlite": E.check_constraint_sql("sqlite")}}}


@router.post("/{emp_id}/emp-no-spelling")
def fix_emp_no_spelling(emp_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Rewrite one employee's number in its normalised spelling — the same number (yb-2026-012 → YB-2026-012), never
    another one. Refused when another record already holds that spelling (two records for one number: a merge, not a
    spelling fix). Audited."""
    if user.role not in _FULL_EMPLOYEE_ROLES:
        raise HTTPException(403, "只有人事可以改工号写法")
    from backend.models.audit_log import AuditLog
    from backend.services.emp_no import normalize_emp_no, wms_roster_block
    emp = require_employee_access(db, emp_id, user, "employees.write")
    normalized = normalize_emp_no(emp.emp_no) or ""
    if not normalized or normalized == emp.emp_no:
        return {"ok": True, "emp_no": emp.emp_no, "changed": False}
    if db.scalar(select(Employee.id).where(Employee.emp_no == normalized, Employee.id != emp.id)) is not None:
        raise HTTPException(409, f"另一份档案已经是 {normalized}：这不是只改写法，请人工核对（可能要合并档案）")
    # B2-I7 (until 2.3): the WMS keys a roster account without an HR login by the number — a new spelling orphans it
    blocked = wms_roster_block(db, emp)
    if blocked:
        raise HTTPException(409, blocked)
    old = emp.emp_no
    emp.emp_no, emp.updated_at = normalized, datetime.utcnow()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="employee.emp_no_spelling",
                    target_table="employees", target_id=str(emp.id), detail=f"{old!r} → {normalized}（只改写法）"))
    db.commit()
    return {"ok": True, "emp_no": normalized, "changed": True, "previous": old}


@router.post("", status_code=201)
def create_employee(
    body: EmployeeCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "employees.write")
    if (body.account_username or "").strip():   # optional: without it the account is named after the person
        from backend.services.login_id import clean_username
        clean_username(body.account_username)
    if not body.account_password or len(body.account_password) < 8:
        raise HTTPException(422, "新员工必须设置至少 8 位初始密码")
    if len(body.account_password.encode("utf-8")) > 72:
        raise HTTPException(422, "初始密码不能超过 72 个 UTF-8 字节")
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=body.supplier_id,
        warehouse=body.primary_warehouse,
        biz_line=body.biz_line,
    )

    if (body.source_type or "own") == "own" and body.hourly_rate is not None:
        from backend.services.access import business_date
        from backend.services.labor_law import minimum_wage_floor
        start = body.join_date or business_date()
        floor = minimum_wage_floor(db, max(start, business_date()))
        if body.hourly_rate < floor:
            raise HTTPException(400, f"时薪 €{body.hourly_rate:.2f} 低于适用的最低工资 €{floor:.2f}/h（MiLoG）")

    emp_data = body.model_dump(exclude={"account_username", "account_password", "account_lang"})
    _check_personnel_data(Employee(), emp_data)
    from backend.services.departments import require_department
    from backend.services.positions import by_name as position_named, require_position
    emp_data["department"] = require_department(db, emp_data.get("department"))
    emp_data["position"] = require_position(db, emp_data.get("position"))
    if emp_data.get("position") and not emp_data.get("org_tier"):
        emp_data["org_tier"] = position_named(db, emp_data["position"]).tier   # 组织层级 from the 职位表
    if emp_data.get("email"):
        from backend.services.login_id import check_employee_email
        check_employee_email(db, emp_data["email"])   # the e-mail logs the worker in: one person each
    if emp_data.get("org_tier"):
        from backend.services.org import check_employee
        check_employee(db, Employee(**emp_data))   # 组织层级: office / region tier records have no warehouse
    emp = _add_with_emp_no(db, lambda emp_no: Employee(**emp_data, emp_no=emp_no))
    account = _create_employee_account(
        db,
        emp,
        username=body.account_username,
        initial_secret=body.account_password,
        actor=user,
        lang=body.account_lang,
    )
    from backend.services.hr_management import ensure_onboarding_tasks
    from backend.services.role_sync import follow_position
    ensure_onboarding_tasks(db, emp, user.display_name)
    _audit_changes(db, user, emp, {k: None for k, v in emp_data.items() if v not in (None, "")}, "employee.create")
    role_change = follow_position(db, emp, user)   # the account takes the position's role (an office role: confirmed)
    from backend.services.account_sync import follow_record
    follow_record(db, emp, user, why="新建员工")   # 花名册 → 账号: name, e-mail, warehouse
    from backend.services.onboarding_docs import open_on_hire
    open_on_hire(db, emp, user.display_name)       # 入职材料 (F-47): what the roster does not have yet is asked for

    db.commit()
    db.refresh(emp)
    out = _strip_sensitive(EmployeeOut.model_validate(emp).model_dump(), user.role)
    out["account_username"] = account.username   # HR tells the worker (it may have been made from the name)
    out["role_change"] = role_change
    return out


@router.get("/{emp_id}")
def get_employee(
    emp_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    emp = require_employee_access(db, emp_id, user)
    d = EmployeeOut.model_validate(emp).model_dump()
    return _strip_sensitive(d, user.role)


@router.put("/{emp_id}")
def update_employee(
    emp_id: int,
    body: EmployeeUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    emp = require_employee_access(db, emp_id, user, "employees.write")

    data = body.model_dump(exclude_unset=True)
    account_username = data.pop("account_username", None)
    account_password = data.pop("account_password", None)
    account_lang = data.pop("account_lang", None)
    protected = {"hourly_rate", "status", "leave_date"}
    if protected.intersection(data):
        raise HTTPException(409, "时薪、离职日期和员工状态只能通过已执行的人事审批变更")
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=data.get("supplier_id", emp.supplier_id),
        warehouse=data.get("primary_warehouse", emp.primary_warehouse),
        biz_line=data.get("biz_line", emp.biz_line),
    )
    sites_before = (emp.primary_warehouse, emp.secondary_warehouses)
    if (data.get("email") or "").strip().lower() not in ("", (emp.email or "").strip().lower()):
        from backend.services.login_id import check_employee_email
        check_employee_email(db, data["email"], emp)   # a changed e-mail logs the worker in: one person each
    if user.role not in _FULL_EMPLOYEE_ROLES:
        # Art. 9 GDPR data are HR's: another account never sees them (personnel file), so it does not overwrite them either
        data.pop("severe_disability", None)
        data.pop("church_tax", None)
    _check_personnel_data(emp, data)
    if "department" in data:
        from backend.services.departments import require_department
        data["department"] = require_department(db, data["department"], emp.department)
    if "position" in data:
        from backend.services.positions import require_position
        data["position"] = require_position(db, data["position"], emp.position)
    before = {k: getattr(emp, k) for k in data if hasattr(emp, k)}
    for k, v in data.items():
        setattr(emp, k, v)
    _audit_changes(db, user, emp, before, "employee.update")   # every change of a record leaves a trace (F-29)
    role_change = None
    if "position" in data and data["position"] != before.get("position"):
        from backend.services.role_sync import follow_position
        role_change = follow_position(db, emp, user)   # the account follows the position (office roles: confirmed)
    if {"org_tier", "primary_warehouse", "secondary_warehouses"} & set(data):
        from backend.services.org import check_employee
        check_employee(db, emp)   # 组织层级: office / region tier records have no warehouse
    sites_changed = (emp.primary_warehouse, emp.secondary_warehouses) != sites_before

    if emp.user_id is None:
        _create_employee_account(
            db,
            emp,
            username=account_username,
            initial_secret=account_password,
            actor=user,
            lang=account_lang,
        )
        from backend.services.role_sync import follow_position
        role_change = follow_position(db, emp, user)
        from backend.services.account_sync import follow_record
        follow_record(db, emp, user, why="补建账号")
    elif account_username or account_password:
        raise HTTPException(409, "员工账号已存在，请在用户管理中修改账号或密码")
    else:
        # 花名册 → 账号: what changed here (name, e-mail, home warehouse) moves to the linked account
        from backend.services.account_sync import follow_record
        follow_record(db, emp, user, changed=[k for k in ("name", "email", "primary_warehouse")
                                              if k in data and data[k] != before.get(k)], why="花名册编辑")

    emp.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(emp)
    if sites_changed and emp.user_id and (account := db.get(User, emp.user_id)) is not None:
        # home / secondary warehouse changed: a worker's client-WMS access follows them (services/wms_sso.access_for),
        # so end the sessions in every WMS they may no longer enter (in the background; an unreachable WMS never blocks)
        from backend.services.wms_sso import revoke_lost
        revoke_lost(db, account)
    out = _strip_sensitive(EmployeeOut.model_validate(emp).model_dump(), user.role)
    out["role_change"] = role_change
    return out


@router.delete("/{emp_id}", status_code=204)
def delete_employee(
    emp_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "employees.write")
    require_employee_access(db, emp_id, user, "employees.write")
    raise HTTPException(409, "员工离职必须提交并执行离职审批")
