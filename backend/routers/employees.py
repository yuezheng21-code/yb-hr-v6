"""
渊博579 HR V7 — Employees Router
"""
from __future__ import annotations
import csv
import io
import re
import secrets
from datetime import datetime
from typing import Optional
import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from backend.database import get_db
from backend.models.employee import Employee
from backend.models.user import User
from backend.schemas.employee import EmployeeCreate, EmployeeUpdate, EmployeeOut
from backend.middleware.auth import get_current_user
from backend.services.access import (
    require_permission,
    require_employee_access,
    require_employee_assignment_scope,
    scoped_employees,
)

router = APIRouter(prefix="/api/v1/employees", tags=["employees"])

_SENSITIVE = {"tax_id", "social_security_no", "iban"}
_ALLOWED_ROLES_SENSITIVE = {"admin", "hr", "fin"}
_ALLOWED_ROLES_PPE = {"admin", "hr", "wh", "mgr", "sup"}


def _strip_sensitive(emp_dict: dict, role: str) -> dict:
    if role not in _ALLOWED_ROLES_SENSITIVE:
        for f in _SENSITIVE:
            emp_dict[f] = None
    if role not in _ALLOWED_ROLES_PPE:
        emp_dict["shoe_size"] = None
    return emp_dict


def _next_emp_no(db: Session) -> str:
    year = datetime.utcnow().year
    prefix = f"YB-{year}-"
    max_no = db.scalar(
        select(func.max(Employee.emp_no)).where(Employee.emp_no.like(f"{prefix}%"))
    )
    if max_no:
        try:
            seq = int(max_no.split("-")[-1]) + 1
        except (ValueError, IndexError):
            seq = 1
    else:
        seq = 1
    return f"{prefix}{seq:03d}"


def _create_employee_account(
    db: Session,
    employee: Employee,
    *,
    username: Optional[str] = None,
    initial_secret: Optional[str] = None,
) -> User:
    """Create the normal login account required for a newly filed employee."""
    requested_username = (username or "").strip()
    account_username = requested_username or f"employee_{employee.id}"
    if not account_username:
        raise HTTPException(400, "员工账号用户名不能为空")
    if len(account_username) > 50:
        raise HTTPException(400, "员工账号用户名不能超过 50 个字符")
    if db.scalar(select(User.id).where(User.username == account_username)):
        if requested_username:
            raise HTTPException(409, "员工账号用户名已被使用")
        suffix = 1
        while True:
            base = account_username[: 49 - len(str(suffix))]
            candidate = f"{base}_{suffix}"
            if not db.scalar(select(User.id).where(User.username == candidate)):
                account_username = candidate
                break
            suffix += 1
    if initial_secret is not None and initial_secret != "" and len(initial_secret) < 6:
        raise HTTPException(400, "初始密码至少 6 位")

    # When HR does not issue an initial password, create a cryptographically
    # random one. An administrator can safely set a known password later.
    initial_password = initial_secret or secrets.token_urlsafe(32)
    account = User(
        username=account_username,
        password_hash=bcrypt.hashpw(initial_password.encode(), bcrypt.gensalt()).decode(),
        display_name=employee.name,
        role="worker",
        account_category="employee" if employee.status == "active" else "terminated",
        is_active=employee.status == "active",
    )
    db.add(account)
    db.flush()
    employee.user_id = account.id
    return account


def _apply_row_filter(stmt, user: User):
    return scoped_employees(stmt, user)


@router.get("", response_model=list[EmployeeOut])
def list_employees(
    status: Optional[str] = Query(None),
    biz_line: Optional[str] = Query(None),
    source_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    skip: int = 0,
    limit: int = 100,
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
        stmt = stmt.where(
            Employee.name.ilike(f"%{q_escaped}%") | Employee.emp_no.ilike(f"%{q_escaped}%") | Employee.phone.ilike(f"%{q_escaped}%")
        )
    emps = db.scalars(stmt.offset(skip).limit(limit)).all()
    result = []
    for emp in emps:
        d = EmployeeOut.model_validate(emp).model_dump()
        result.append(_strip_sensitive(d, user.role))
    return result


@router.get("/export")
def export_employees(
    status: Optional[str] = Query(None),
    source_type: Optional[str] = Query(None),
    biz_line: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Export employee roster as CSV (admin/hr only)."""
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

    # Build CSV
    output = io.StringIO()
    writer = csv.writer(output)
    headers = [
        "emp_no", "name", "phone", "email", "nationality", "gender",
        "biz_line", "primary_warehouse", "position", "grade",
        "settlement_type", "hourly_rate", "status", "source_type",
        "join_date", "leave_date", "department", "notes",
    ]
    # Sensitive fields only for admin/hr/fin
    if user.role in _ALLOWED_ROLES_SENSITIVE:
        headers += ["tax_id", "social_security_no", "iban"]

    writer.writerow(headers)
    for emp in employees:
        row = [
            emp.emp_no, emp.name, emp.phone, emp.email, emp.nationality,
            emp.gender, emp.biz_line, emp.primary_warehouse, emp.position,
            emp.grade, emp.settlement_type, emp.hourly_rate, emp.status,
            emp.source_type, emp.join_date, emp.leave_date, emp.department,
            emp.notes,
        ]
        if user.role in _ALLOWED_ROLES_SENSITIVE:
            row += [emp.tax_id, emp.social_security_no, emp.iban]
        writer.writerow(row)

    csv_data = output.getvalue().encode("utf-8-sig")
    period = datetime.utcnow().strftime("%Y%m%d")
    filename = f"employees_{period}.csv"
    return StreamingResponse(
        io.BytesIO(csv_data),
        media_type="text/csv; charset=utf-8-sig",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("", response_model=EmployeeOut, status_code=201)
def create_employee(
    body: EmployeeCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "employees.write")
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=body.supplier_id,
        warehouse=body.primary_warehouse,
        biz_line=body.biz_line,
    )

    emp_no = _next_emp_no(db)
    emp_data = body.model_dump(exclude={"account_username", "account_password"})
    emp = Employee(**emp_data, emp_no=emp_no)
    db.add(emp)
    db.flush()
    _create_employee_account(
        db,
        emp,
        username=body.account_username,
        initial_secret=body.account_password,
    )

    db.commit()
    db.refresh(emp)
    return _strip_sensitive(EmployeeOut.model_validate(emp).model_dump(), user.role)


@router.get("/{emp_id}", response_model=EmployeeOut)
def get_employee(
    emp_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    emp = require_employee_access(db, emp_id, user)
    d = EmployeeOut.model_validate(emp).model_dump()
    return _strip_sensitive(d, user.role)


@router.put("/{emp_id}", response_model=EmployeeOut)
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
    for k, v in data.items():
        setattr(emp, k, v)

    if emp.user_id is None:
        _create_employee_account(
            db,
            emp,
            username=account_username,
            initial_secret=account_password,
        )
    elif account_username or account_password:
        raise HTTPException(409, "员工账号已存在，请在用户管理中修改账号或密码")
    else:
        linked_account = db.get(User, emp.user_id)
        if linked_account:
            linked_account.display_name = emp.name

    emp.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(emp)
    return _strip_sensitive(EmployeeOut.model_validate(emp).model_dump(), user.role)


@router.delete("/{emp_id}", status_code=204)
def delete_employee(
    emp_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "employees.write")
    require_employee_access(db, emp_id, user, "employees.write")
    raise HTTPException(409, "员工离职必须提交并执行离职审批")
