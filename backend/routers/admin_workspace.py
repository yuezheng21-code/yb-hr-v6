"""Admin-only register for company administration and management follow-up."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.admin_workspace import (
    AdminWorkspaceAttachment, AdminWorkspaceCommunication, AdminWorkspaceItem,
)
from backend.models.employee import Employee
from backend.models.personnel import FileBlob
from backend.models.user import User
from backend.models.website import Lead
from backend.services.file_store import blob_meta, file_response, store_upload

router = APIRouter(prefix="/api/v1/admin-workspace", tags=["admin-workspace"])

CATEGORIES = {
    "tax": "税务沟通",
    "legal": "法务事项",
    "government": "政府往来",
    "materials": "物料准备",
    "worker_support": "员工支持文件",
    "client_due_diligence": "潜在客户背调",
    "strategy": "公司方向与决策",
}
STATUSES = {"open", "in_progress", "waiting_external", "waiting_internal", "completed", "archived"}
PRIORITIES = {"low", "normal", "high", "urgent"}
OPEN_STATUSES = {"open", "in_progress", "waiting_external", "waiting_internal"}
COMMUNICATION_DIRECTIONS = {"inbound", "outbound", "internal"}
COMMUNICATION_CHANNELS = {"email", "phone", "post", "portal", "meeting", "other"}
MAX_DETAILS_BYTES = 20_000


def _admin_only(user: User) -> None:
    if user.role not in {"admin", "office_admin"}:   # 行政 (services/org.py) and the system administrator
        raise HTTPException(status_code=403, detail="仅行政和管理员可访问行政工作台")


def _actor(user: User) -> str:
    return user.display_name or user.username


def _validate_details(value: Optional[dict]) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 60:
        raise ValueError("details 必须是最多 60 个字段的对象")
    if len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")) > MAX_DETAILS_BYTES:
        raise ValueError("补充信息过长")
    return value


class WorkItemCreate(BaseModel):
    category: str
    title: str = Field(..., min_length=1, max_length=200)
    organization: Optional[str] = Field(None, max_length=200)
    reference_no: Optional[str] = Field(None, max_length=120)
    owner: Optional[str] = Field(None, max_length=100)
    status: str = "open"
    priority: str = "normal"
    due_date: Optional[date] = None
    related_employee_id: Optional[int] = Field(None, ge=1)
    related_lead_id: Optional[int] = Field(None, ge=1)
    summary: Optional[str] = Field(None, max_length=8000)
    details: dict = Field(default_factory=dict)

    @field_validator("category")
    @classmethod
    def _category(cls, value: str) -> str:
        value = value.strip()
        if value not in CATEGORIES:
            raise ValueError("未知行政事项类型")
        return value

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("标题不能为空")
        return value

    @field_validator("status")
    @classmethod
    def _status(cls, value: str) -> str:
        if value not in STATUSES:
            raise ValueError("未知事项状态")
        return value

    @field_validator("priority")
    @classmethod
    def _priority(cls, value: str) -> str:
        if value not in PRIORITIES:
            raise ValueError("未知优先级")
        return value

    @field_validator("details")
    @classmethod
    def _details(cls, value: dict) -> dict:
        return _validate_details(value)


class WorkItemUpdate(BaseModel):
    category: Optional[str] = None
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    organization: Optional[str] = Field(None, max_length=200)
    reference_no: Optional[str] = Field(None, max_length=120)
    owner: Optional[str] = Field(None, max_length=100)
    status: Optional[str] = None
    priority: Optional[str] = None
    due_date: Optional[date] = None
    related_employee_id: Optional[int] = Field(None, ge=1)
    related_lead_id: Optional[int] = Field(None, ge=1)
    summary: Optional[str] = Field(None, max_length=8000)
    details: Optional[dict] = None

    @field_validator("category")
    @classmethod
    def _category(cls, value: Optional[str]) -> Optional[str]:
        value = value.strip() if value is not None else value
        if value is not None and value not in CATEGORIES:
            raise ValueError("未知行政事项类型")
        return value

    @field_validator("title")
    @classmethod
    def _title(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("标题不能为空")
        return value

    @field_validator("status")
    @classmethod
    def _status(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in STATUSES:
            raise ValueError("未知事项状态")
        return value

    @field_validator("priority")
    @classmethod
    def _priority(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in PRIORITIES:
            raise ValueError("未知优先级")
        return value

    @field_validator("details")
    @classmethod
    def _details(cls, value: Optional[dict]) -> Optional[dict]:
        return _validate_details(value) if value is not None else value


class CommunicationCreate(BaseModel):
    direction: str = "outbound"
    channel: str = "email"
    occurred_at: Optional[datetime] = None
    subject: Optional[str] = Field(None, max_length=200)
    summary: str = Field(..., min_length=1, max_length=8000)
    next_action: Optional[str] = Field(None, max_length=4000)

    @field_validator("direction")
    @classmethod
    def _direction(cls, value: str) -> str:
        if value not in COMMUNICATION_DIRECTIONS:
            raise ValueError("未知沟通方向")
        return value

    @field_validator("channel")
    @classmethod
    def _channel(cls, value: str) -> str:
        if value not in COMMUNICATION_CHANNELS:
            raise ValueError("未知沟通渠道")
        return value

    @field_validator("summary")
    @classmethod
    def _summary(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("沟通摘要不能为空")
        return value


def _validate_links(db: Session, employee_id: Optional[int], lead_id: Optional[int]) -> None:
    if employee_id is not None and db.get(Employee, employee_id) is None:
        raise HTTPException(status_code=404, detail="员工档案不存在")
    if lead_id is not None and db.get(Lead, lead_id) is None:
        raise HTTPException(status_code=404, detail="客户线索不存在")


def _item_dict(db: Session, item: AdminWorkspaceItem, attachment_rows=None) -> dict:
    try:
        details = json.loads(item.details_json or "{}")
        if not isinstance(details, dict):
            details = {}
    except (TypeError, json.JSONDecodeError):
        details = {}
    attachments = attachment_rows
    if attachments is None:
        attachments = db.execute(
            select(AdminWorkspaceAttachment, FileBlob)
            .join(FileBlob, FileBlob.id == AdminWorkspaceAttachment.file_id)
            .where(
                AdminWorkspaceAttachment.item_id == item.id,
                AdminWorkspaceAttachment.is_deleted.is_(False),
            )
            .order_by(AdminWorkspaceAttachment.created_at.desc())
        ).all()
    return {
        "id": item.id,
        "category": item.category,
        "category_label": CATEGORIES.get(item.category, item.category),
        "title": item.title,
        "organization": item.organization,
        "reference_no": item.reference_no,
        "owner": item.owner,
        "status": item.status,
        "priority": item.priority,
        "due_date": item.due_date,
        "related_employee_id": item.related_employee_id,
        "related_lead_id": item.related_lead_id,
        "summary": item.summary,
        "details": details,
        "attachments": [
            {"id": link.id, **(blob_meta(blob) or {}), "label": link.label,
             "uploaded_by": link.uploaded_by}
            for link, blob in attachments
        ],
        "created_by": item.created_by,
        "completed_at": item.completed_at,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def _communication_dict(row: AdminWorkspaceCommunication) -> dict:
    return {
        "id": row.id,
        "direction": row.direction,
        "channel": row.channel,
        "occurred_at": row.occurred_at,
        "subject": row.subject,
        "summary": row.summary,
        "next_action": row.next_action,
        "created_by": row.created_by,
        "created_at": row.created_at,
    }


def _write_audit(db: Session, user: User, action: str, item: AdminWorkspaceItem, detail: str) -> None:
    db.add(AuditLog(
        username=user.username,
        user_display=user.display_name,
        action=action,
        target_table="admin_workspace_items",
        target_id=str(item.id),
        detail=detail[:1000],
    ))


@router.get("/summary")
def summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    today = datetime.now(ZoneInfo("Europe/Berlin")).date()
    open_filter = AdminWorkspaceItem.status.in_(OPEN_STATUSES)
    grouped = db.execute(
        select(AdminWorkspaceItem.category, func.count(AdminWorkspaceItem.id))
        .where(open_filter)
        .group_by(AdminWorkspaceItem.category)
    ).all()
    overdue = db.scalar(select(func.count(AdminWorkspaceItem.id)).where(
        open_filter, AdminWorkspaceItem.due_date.is_not(None), AdminWorkspaceItem.due_date < today
    )) or 0
    due_7 = db.scalar(select(func.count(AdminWorkspaceItem.id)).where(
        open_filter, AdminWorkspaceItem.due_date >= today,
        AdminWorkspaceItem.due_date <= today + timedelta(days=7)
    )) or 0
    waiting_external = db.scalar(select(func.count(AdminWorkspaceItem.id)).where(
        AdminWorkspaceItem.status == "waiting_external"
    )) or 0
    return {
        "overdue": int(overdue),
        "due_7_days": int(due_7),
        "waiting_external": int(waiting_external),
        "open_total": sum(int(count) for _, count in grouped),
        "by_category": {category: int(count) for category, count in grouped},
        "today": today.isoformat(),
    }


@router.get("/options")
def options(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    employees = db.execute(
        select(Employee.id, Employee.emp_no, Employee.name, Employee.status)
        .order_by(Employee.name)
        .limit(1000)
    ).all()
    leads = db.execute(
        select(Lead.id, Lead.lead_no, Lead.company)
        .where(Lead.status.not_in(["spam", "lost"]))
        .order_by(Lead.created_at.desc())
        .limit(500)
    ).all()
    return {
        "employees": [{"id": id_, "emp_no": emp_no, "name": name, "status": status}
                      for id_, emp_no, name, status in employees],
        "leads": [{"id": id_, "lead_no": lead_no, "company": company} for id_, lead_no, company in leads],
        "categories": CATEGORIES,
        "statuses": sorted(STATUSES),
        "priorities": sorted(PRIORITIES),
    }


@router.get("/items")
def list_items(
    category: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None, max_length=150),
    limit: int = Query(250, ge=1, le=500),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    stmt = select(AdminWorkspaceItem)
    if category:
        if category not in CATEGORIES:
            raise HTTPException(status_code=400, detail="未知行政事项类型")
        stmt = stmt.where(AdminWorkspaceItem.category == category)
    if status:
        if status not in STATUSES:
            raise HTTPException(status_code=400, detail="未知事项状态")
        stmt = stmt.where(AdminWorkspaceItem.status == status)
    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(or_(
            AdminWorkspaceItem.title.ilike(needle),
            AdminWorkspaceItem.organization.ilike(needle),
            AdminWorkspaceItem.reference_no.ilike(needle),
            AdminWorkspaceItem.owner.ilike(needle),
            AdminWorkspaceItem.summary.ilike(needle),
        ))
    stmt = stmt.order_by(
        case((AdminWorkspaceItem.due_date.is_(None), 1), else_=0),
        AdminWorkspaceItem.due_date.asc(),
        AdminWorkspaceItem.created_at.desc(),
    ).limit(limit)
    items = db.scalars(stmt).all()
    if not items:
        return []
    attachments_by_item = defaultdict(list)
    attachment_rows = db.execute(
        select(AdminWorkspaceAttachment, FileBlob)
        .join(FileBlob, FileBlob.id == AdminWorkspaceAttachment.file_id)
        .where(
            AdminWorkspaceAttachment.item_id.in_([item.id for item in items]),
            AdminWorkspaceAttachment.is_deleted.is_(False),
        )
        .order_by(AdminWorkspaceAttachment.created_at.desc())
    ).all()
    for attachment, blob in attachment_rows:
        attachments_by_item[attachment.item_id].append((attachment, blob))
    return [_item_dict(db, item, attachments_by_item[item.id]) for item in items]


@router.get("/items/{item_id}")
def get_item(item_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    item = db.get(AdminWorkspaceItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="行政事项不存在")
    return _item_dict(db, item)


@router.get("/items/{item_id}/communications")
def list_communications(item_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    if db.get(AdminWorkspaceItem, item_id) is None:
        raise HTTPException(status_code=404, detail="行政事项不存在")
    rows = db.scalars(
        select(AdminWorkspaceCommunication)
        .where(AdminWorkspaceCommunication.item_id == item_id)
        .order_by(AdminWorkspaceCommunication.occurred_at.desc(), AdminWorkspaceCommunication.id.desc())
        .limit(200)
    ).all()
    return [_communication_dict(row) for row in rows]


@router.post("/items/{item_id}/communications", status_code=201)
def add_communication(
    item_id: int,
    body: CommunicationCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    item = db.get(AdminWorkspaceItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="行政事项不存在")
    row = AdminWorkspaceCommunication(
        item_id=item.id,
        direction=body.direction,
        channel=body.channel,
        occurred_at=body.occurred_at or datetime.utcnow(),
        subject=body.subject.strip() if body.subject else None,
        summary=body.summary,
        next_action=body.next_action.strip() if body.next_action else None,
        created_by=_actor(user),
    )
    db.add(row)
    db.flush()
    _write_audit(db, user, "admin_item_communication", item, f"记录沟通：{body.direction}/{body.channel}")
    db.commit()
    db.refresh(row)
    return _communication_dict(row)


@router.post("/items", status_code=201)
def create_item(body: WorkItemCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    _validate_links(db, body.related_employee_id, body.related_lead_id)
    item = AdminWorkspaceItem(
        category=body.category,
        title=body.title,
        organization=body.organization.strip() if body.organization else None,
        reference_no=body.reference_no.strip() if body.reference_no else None,
        owner=body.owner.strip() if body.owner else None,
        status=body.status,
        priority=body.priority,
        due_date=body.due_date,
        related_employee_id=body.related_employee_id,
        related_lead_id=body.related_lead_id,
        summary=body.summary.strip() if body.summary else None,
        details_json=json.dumps(body.details, ensure_ascii=False, default=str),
        created_by=_actor(user),
        completed_at=datetime.utcnow() if body.status == "completed" else None,
    )
    db.add(item)
    db.flush()
    _write_audit(db, user, "admin_item_create", item, f"{body.category}: 新建行政事项")
    db.commit()
    db.refresh(item)
    return _item_dict(db, item)


@router.put("/items/{item_id}")
def update_item(
    item_id: int,
    body: WorkItemUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    item = db.get(AdminWorkspaceItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="行政事项不存在")
    changes = body.model_dump(exclude_unset=True)
    for key in ("category", "title", "status", "priority"):
        if key in changes and changes[key] is None:
            raise HTTPException(status_code=422, detail=f"{key} 不能为空")
    employee_id = changes.get("related_employee_id", item.related_employee_id)
    lead_id = changes.get("related_lead_id", item.related_lead_id)
    _validate_links(db, employee_id, lead_id)
    old_status = item.status
    for key, value in changes.items():
        if key == "details":
            item.details_json = json.dumps(value or {}, ensure_ascii=False, default=str)
        elif key in {"organization", "reference_no", "owner", "summary"}:
            setattr(item, key, value.strip() if isinstance(value, str) and value.strip() else None)
        elif key == "title":
            item.title = value.strip()
        else:
            setattr(item, key, value)
    if item.status == "completed" and old_status != "completed":
        item.completed_at = datetime.utcnow()
    elif item.status != "completed":
        item.completed_at = None
    _write_audit(db, user, "admin_item_update", item, f"更新行政事项：{item.category}")
    db.commit()
    db.refresh(item)
    return _item_dict(db, item)


@router.post("/items/{item_id}/attachments", status_code=201)
async def add_attachment(
    item_id: int,
    file: UploadFile = File(...),
    label: Optional[str] = Query(None, max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    item = db.get(AdminWorkspaceItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="行政事项不存在")
    blob = await store_upload(db, file, _actor(user))
    attachment = AdminWorkspaceAttachment(
        item_id=item.id,
        file_id=blob.id,
        label=label.strip()[:200] if label and label.strip() else None,
        uploaded_by=_actor(user),
    )
    db.add(attachment)
    db.flush()
    _write_audit(db, user, "admin_item_attachment", item, "新增行政事项附件")
    db.commit()
    db.refresh(attachment)
    return {"id": attachment.id, **(blob_meta(blob) or {}), "label": attachment.label,
            "uploaded_by": attachment.uploaded_by}


@router.get("/items/{item_id}/attachments/{attachment_id}/file")
def download_attachment(
    item_id: int,
    attachment_id: int,
    inline: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    attachment = db.scalar(select(AdminWorkspaceAttachment).where(
        AdminWorkspaceAttachment.id == attachment_id,
        AdminWorkspaceAttachment.item_id == item_id,
        AdminWorkspaceAttachment.is_deleted.is_(False),
    ))
    if attachment is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    blob = db.get(FileBlob, attachment.file_id)
    if blob is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    return file_response(blob, inline=inline)


@router.delete("/items/{item_id}/attachments/{attachment_id}")
def remove_attachment(
    item_id: int,
    attachment_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    item = db.get(AdminWorkspaceItem, item_id)
    attachment = db.scalar(select(AdminWorkspaceAttachment).where(
        AdminWorkspaceAttachment.id == attachment_id,
        AdminWorkspaceAttachment.item_id == item_id,
        AdminWorkspaceAttachment.is_deleted.is_(False),
    ))
    if item is None or attachment is None:
        raise HTTPException(status_code=404, detail="事项或附件不存在")
    attachment.is_deleted = True
    _write_audit(db, user, "admin_item_attachment_remove", item, "移除行政事项附件")
    db.commit()
    return {"ok": True}
