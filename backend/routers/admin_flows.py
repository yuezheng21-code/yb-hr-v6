"""Cross-functional hand-offs and administrative asset registry."""
from __future__ import annotations

import json
import secrets
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.admin_workspace import (
    AdminManagedAsset, AdminWorkflowAttachment, AdminWorkflowEvent,
    AdminWorkflowRequest, IdempotencyRecord,
)
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.message import SystemMessage
from backend.models.personnel import FileBlob
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers.directory import clean_usernames, load_people, role_label
from backend.services.access import business_date
from backend.services.file_store import blob_meta, file_response, store_upload
from backend.services.idempotency import existing_response, record_response

router = APIRouter(prefix="/api/v1/admin-workspace", tags=["admin-flows"])

FLOW_TYPES = {
    "material_requisition": "仓库物料/服务申请",
    "customer_collection": "客户催款通知",
    "company_info_change": "公司信息变更通知",
    "price_change_notice": "涨价通知",
    "employee_warning": "员工书面警告",
    "employee_termination": "员工解约/离职文书",
    "other_external_letter": "其他对外文书",
    "advisor_consultation": "外部顾问咨询（行政对接）",
}
FLOW_STEPS = {
    "material_requisition": ["regional_review", "operations_forward", "admin_processing", "completed"],
    "customer_collection": ["admin_draft", "sent"],
    "company_info_change": ["admin_draft", "sent"],
    "price_change_notice": ["finance_review", "admin_draft", "sent"],
    "employee_warning": ["hr_review", "finance_review", "admin_draft", "sent"],
    "employee_termination": ["hr_review", "finance_review", "admin_draft", "sent"],
    "other_external_letter": ["admin_draft", "sent"],
    # any department asks; 行政 contacts the responsible external advisor and records the answer
    "advisor_consultation": ["admin_processing", "completed"],
}
STAGE_ROLE = {
    "regional_review": "mgr", "operations_forward": "mgr", "operations_review": "mgr",
    "hr_review": "hr", "finance_review": "fin", "admin_draft": "admin", "admin_processing": "admin",
}
ASSET_TYPES = {"fuel_card", "vehicle", "internet", "mobile", "office", "equipment", "insurance", "other"}
ASSET_STATUSES = {"active", "pending", "maintenance", "ended"}
PRIORITIES = {"low", "normal", "high", "urgent"}
WORKFLOW_ROLES = {"admin", "hr", "fin", "mgr", "wh", "office_admin"}
MAX_DETAILS_BYTES = 40_000
MAX_HANDLERS = 10


def _actor(user: User) -> str:
    return user.display_name or user.username


def _require_flow_user(user: User) -> None:
    if user.role not in WORKFLOW_ROLES:
        raise HTTPException(403, "当前账号不能使用跨部门流转")


def _details(value: Optional[dict]) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 80:
        raise ValueError("details 必须是最多 80 个字段的对象")
    if len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")) > MAX_DETAILS_BYTES:
        raise ValueError("补充信息过长")
    return value


def _safe_asset_details(value: Optional[dict]) -> dict:
    value = _details(value)
    forbidden = ("pin", "password", "secret", "token", "full_card", "card_number", "iban")
    if any(any(word in str(key).lower() for word in forbidden) for key in value):
        raise ValueError("不得在资产档案保存密码、PIN、完整卡号或银行账户信息")
    return value


class WorkflowCreate(BaseModel):
    request_type: str
    title: str = Field(..., min_length=1, max_length=200)
    summary: Optional[str] = Field(None, max_length=8000)
    details: dict = Field(default_factory=dict)
    related_employee_id: Optional[int] = Field(None, ge=1)
    warehouse_code: Optional[str] = Field(None, max_length=10)
    due_date: Optional[date] = None
    priority: str = "normal"
    # usernames who should take the first stage (must hold that stage's role, or be admin); empty = the whole role
    handlers: Optional[list[str]] = Field(None, max_length=MAX_HANDLERS)

    @field_validator("request_type")
    @classmethod
    def valid_type(cls, value: str) -> str:
        if value not in FLOW_TYPES:
            raise ValueError("未知流转类型")
        return value

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("标题不能为空")
        return value

    @field_validator("priority")
    @classmethod
    def valid_priority(cls, value: str) -> str:
        if value not in PRIORITIES:
            raise ValueError("未知优先级")
        return value

    @field_validator("details")
    @classmethod
    def bounded_details(cls, value: dict) -> dict:
        return _details(value)


class WorkflowTransition(BaseModel):
    action: str
    note: Optional[str] = Field(None, max_length=8000)
    document_subject: Optional[str] = Field(None, max_length=200)
    document_body: Optional[str] = Field(None, max_length=20_000)
    recipient: Optional[str] = Field(None, max_length=200)
    # approve / forward: who takes the next stage (must hold that stage's role, or be admin); empty = the whole role
    handlers: Optional[list[str]] = Field(None, max_length=MAX_HANDLERS)

    @field_validator("action")
    @classmethod
    def valid_action(cls, value: str) -> str:
        if value not in {"approve", "reject", "return", "forward", "save_draft", "send", "complete"}:
            raise ValueError("未知流转动作")
        return value


class AssetCreate(BaseModel):
    asset_type: str
    asset_code: Optional[str] = Field(None, max_length=80)
    name: str = Field(..., min_length=1, max_length=200)
    provider: Optional[str] = Field(None, max_length=200)
    warehouse_code: Optional[str] = Field(None, max_length=10)
    assigned_to: Optional[str] = Field(None, max_length=100)
    status: str = "active"
    monthly_cost: Optional[float] = Field(None, ge=0)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    next_action_date: Optional[date] = None
    owner_entity_id: Optional[int] = Field(None, ge=1)       # 所属公司
    user_entity_id: Optional[int] = Field(None, ge=1)        # 使用公司
    intercompany_rent_monthly: Optional[float] = Field(None, ge=0, le=100_000)  # 集团内部月租，净额 €
    details: dict = Field(default_factory=dict)
    notes: Optional[str] = Field(None, max_length=8000)

    @field_validator("asset_type")
    @classmethod
    def valid_type(cls, value: str) -> str:
        if value not in ASSET_TYPES:
            raise ValueError("未知资产类别")
        return value

    @field_validator("status")
    @classmethod
    def valid_status(cls, value: str) -> str:
        if value not in ASSET_STATUSES:
            raise ValueError("未知资产状态")
        return value

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("资产名称不能为空")
        return value

    @field_validator("details")
    @classmethod
    def safe_details(cls, value: dict) -> dict:
        return _safe_asset_details(value)


class AssetUpdate(BaseModel):
    asset_type: Optional[str] = None
    asset_code: Optional[str] = Field(None, max_length=80)
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    provider: Optional[str] = Field(None, max_length=200)
    warehouse_code: Optional[str] = Field(None, max_length=10)
    assigned_to: Optional[str] = Field(None, max_length=100)
    status: Optional[str] = None
    monthly_cost: Optional[float] = Field(None, ge=0)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    next_action_date: Optional[date] = None
    owner_entity_id: Optional[int] = Field(None, ge=1)
    user_entity_id: Optional[int] = Field(None, ge=1)
    intercompany_rent_monthly: Optional[float] = Field(None, ge=0, le=100_000)
    details: Optional[dict] = None
    notes: Optional[str] = Field(None, max_length=8000)

    @field_validator("asset_type")
    @classmethod
    def valid_type(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in ASSET_TYPES:
            raise ValueError("未知资产类别")
        return value

    @field_validator("status")
    @classmethod
    def valid_status(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in ASSET_STATUSES:
            raise ValueError("未知资产状态")
        return value

    @field_validator("details")
    @classmethod
    def safe_details(cls, value: Optional[dict]) -> Optional[dict]:
        return _safe_asset_details(value) if value is not None else value


def _handlers(row) -> list[str]:
    """The usernames named for the current stage (handlers_json), tolerant of legacy rows and test stubs."""
    raw = getattr(row, "handlers_json", None)
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(v) for v in value if isinstance(v, str) and v] if isinstance(value, list) else []


def _named_handlers(row) -> list[str]:
    """Who exactly may act now: the handler list, or the single assigned username of older rows."""
    names = _handlers(row)
    owner = getattr(row, "current_owner_username", None)
    if owner and owner not in names:
        names = [owner, *names]
    return names


def _is_named_handler(row, user) -> bool:
    return user.username in _named_handlers(row)


def _set_handlers(row: AdminWorkflowRequest, usernames: list[str]) -> None:
    """Store the picked people; a single pick also fills current_owner_username (the older one-person semantics)."""
    row.handlers_json = json.dumps(usernames, ensure_ascii=False)
    row.current_owner_username = usernames[0] if len(usernames) == 1 else None


def _clear_handlers(row: AdminWorkflowRequest) -> None:
    row.handlers_json = "[]"
    row.current_owner_username = None


def _resolve_handlers(db: Session, usernames: Optional[list[str]], stage: Optional[str]) -> list[str]:
    """Validate the picked usernames for a stage: each must be an active account holding the stage's role,
    or an admin. Returns the cleaned username list (may be empty = the whole role)."""
    names = clean_usernames(usernames, MAX_HANDLERS)
    if not names:
        return []
    role = _role_for_stage(stage) if stage else None
    allowed = {role, "admin"} if role else None
    load_people(db, names, roles=allowed, role_hint=role_label(role) if role else None)
    return names


def _next_stage(row) -> Optional[str]:
    steps = FLOW_STEPS.get(row.request_type, [])
    try:
        return steps[steps.index(row.current_stage) + 1]
    except (ValueError, IndexError):
        return None


def _handler_names(db: Session, rows: list) -> dict[str, str]:
    """username → display name for every handler on the given rows (one query)."""
    wanted = {name for row in rows for name in _named_handlers(row)}
    if not wanted:
        return {}
    return {u.username: (u.display_name or u.username)
            for u in db.scalars(select(User).where(User.username.in_(wanted))).all()}


def _flow_can_view(row: AdminWorkflowRequest, user: User, db: Session) -> bool:
    if user.role == "admin":
        return True
    if user.role == "wh" and not user.bound_warehouse:
        return False
    if row.warehouse_code and (user.bound_warehouse or user.bound_zone):
        warehouse = db.scalar(select(Warehouse).where(Warehouse.code == row.warehouse_code))
        if user.bound_warehouse and user.bound_warehouse.upper() != row.warehouse_code.upper():
            return False
        if user.bound_zone and (warehouse is None or warehouse.zone != user.bound_zone):
            return False
    return row.requested_by == user.username or row.current_owner_role == user.role or \
        _is_named_handler(row, user)


def _warehouse_scope(db: Session, user: User, code: Optional[str]) -> Warehouse:
    if not code:
        raise HTTPException(422, "申请必须关联仓库")
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code.strip().upper()))
    if warehouse is None:
        raise HTTPException(404, "仓库不存在")
    if user.bound_warehouse and user.bound_warehouse.upper() != warehouse.code.upper():
        raise HTTPException(403, "仓库范围不匹配")
    if user.role == "wh" and not user.bound_warehouse:
        raise HTTPException(403, "仓库账号尚未绑定仓库")
    if user.bound_zone and user.bound_zone != warehouse.zone:
        raise HTTPException(403, "大区范围不匹配")
    return warehouse


def _event(db: Session, row: AdminWorkflowRequest, user: User, action: str,
           stage_from: Optional[str], stage_to: Optional[str], note: Optional[str] = None) -> None:
    db.add(AdminWorkflowEvent(
        request_id=row.id, action=action, stage_from=stage_from, stage_to=stage_to,
        actor_username=user.username, actor_display=_actor(user), actor_role=user.role,
        note=note.strip() if note and note.strip() else None,
    ))
    db.add(AuditLog(
        username=user.username, user_display=user.display_name, action=f"admin_flow_{action}",
        target_table="admin_workflow_requests", target_id=str(row.id),
        detail=f"{row.request_no} {stage_from or 'new'} → {stage_to or row.status}"[:1000],
    ))


def _notify(db: Session, user: User, role: Optional[str], row: AdminWorkflowRequest, action: str) -> None:
    """Tell the next people: one direct message per named handler, otherwise the whole role."""
    handlers = _handlers(row)
    if not handlers and not role:
        return
    subject = f"待处理：{FLOW_TYPES.get(row.request_type, row.request_type)} {row.request_no}"
    priority = "high" if row.priority in {"high", "urgent"} else "normal"
    if handlers:
        for name in handlers:
            db.add(SystemMessage(
                sender=user.username, sender_display=_actor(user), recipient=name, subject=subject,
                body=f"{row.title}\n{action}\n已指定由你处理，请在行政流转台查看并处理。",
                msg_type="task", priority=priority, is_broadcast=False,
            ))
        return
    db.add(SystemMessage(
        sender=user.username,
        sender_display=_actor(user),
        recipient_role=role,
        subject=subject,
        body=f"{row.title}\n{action}\n请在行政流转台查看并处理。",
        msg_type="task",
        priority=priority,
        is_broadcast=False,
    ))


def _notify_requester(db: Session, user: User, row: AdminWorkflowRequest, action: str) -> None:
    if user.username == row.requested_by:
        return
    db.add(SystemMessage(
        sender=user.username,
        sender_display=_actor(user),
        recipient=row.requested_by,
        subject=f"申请有更新：{row.request_no}",
        body=f"{row.title}\n{action}\n请查看流转记录并补充或调整。",
        msg_type="alert",
        priority="high",
        is_broadcast=False,
    ))


def _allowed_actions(row: AdminWorkflowRequest, user: User) -> list[str]:
    if row.status in {"completed", "rejected", "returned"}:
        return []
    named = _named_handlers(row)
    if named:
        # people were picked for this stage: only they may act (an admin picked for a finance stage counts)
        if user.username not in named or user.role not in {row.current_owner_role, "admin"}:
            return []
    elif row.current_owner_role != user.role:
        return []
    if row.current_stage in {"regional_review", "operations_review", "hr_review", "finance_review"}:
        # Review stages need a second person: the requester cannot approve their own request.
        if getattr(row, "requested_by", None) == user.username and user.role != "admin":
            return []
        return ["approve", "return", "reject"]
    if row.current_stage == "operations_forward":
        return ["forward", "return"]
    if row.current_stage == "admin_draft":
        return ["save_draft", "send", "return"]
    if row.current_stage == "admin_processing":
        return ["complete", "return"]
    return []


def _flow_dict(row: AdminWorkflowRequest, user: User, events: Optional[list] = None,
               names: Optional[dict[str, str]] = None) -> dict:
    try:
        details = json.loads(row.details_json or "{}")
    except (TypeError, json.JSONDecodeError):
        details = {}
    handlers = _named_handlers(row)
    next_stage = _next_stage(row) if row.status not in {"completed", "rejected", "returned"} else None
    data = {
        "id": row.id, "request_no": row.request_no, "request_type": row.request_type,
        "request_type_label": FLOW_TYPES.get(row.request_type, row.request_type),
        "source_module": row.source_module, "title": row.title, "summary": row.summary,
        "details": details, "related_employee_id": row.related_employee_id,
        "warehouse_code": row.warehouse_code, "due_date": row.due_date, "priority": row.priority,
        "status": row.status, "current_stage": row.current_stage,
        "current_owner_role": row.current_owner_role, "current_owner_username": row.current_owner_username,
        # who exactly holds the current stage (empty = everyone of current_owner_role) and what comes next
        "handlers": handlers, "handler_names": [(names or {}).get(n, n) for n in handlers],
        "next_stage": next_stage, "next_stage_role": _role_for_stage(next_stage) if next_stage else None,
        "requested_by": row.requested_by, "document_subject": row.document_subject,
        "recipient": row.recipient, "sent_at": row.sent_at, "created_at": row.created_at,
        "updated_at": row.updated_at, "allowed_actions": _allowed_actions(row, user),
    }
    if user.role in {"admin", "hr", "fin"} or row.requested_by == user.username:
        data["document_body"] = row.document_body
    if events is not None:
        data["events"] = [{
            "action": e.action, "stage_from": e.stage_from, "stage_to": e.stage_to,
            "actor_display": e.actor_display, "actor_role": e.actor_role,
            "note": e.note, "created_at": e.created_at,
        } for e in events]
    return data


def _asset_dict(row: AdminManagedAsset) -> dict:
    try:
        details = json.loads(row.details_json or "{}")
    except (TypeError, json.JSONDecodeError):
        details = {}
    return {
        "id": row.id, "asset_type": row.asset_type, "asset_code": row.asset_code,
        "name": row.name, "provider": row.provider, "warehouse_code": row.warehouse_code,
        "assigned_to": row.assigned_to, "status": row.status, "monthly_cost": row.monthly_cost,
        "start_date": row.start_date, "end_date": row.end_date,
        "next_action_date": row.next_action_date, "details": details, "notes": row.notes,
        "owner_entity_id": row.owner_entity_id, "user_entity_id": row.user_entity_id,
        "intercompany_rent_monthly": row.intercompany_rent_monthly,
        "created_by": row.created_by, "created_at": row.created_at, "updated_at": row.updated_at,
    }


def _check_asset_terms(db: Session, owner_id: Optional[int], user_id: Optional[int], rent: Optional[float],
                       start: Optional[date], end: Optional[date]) -> None:
    """所属公司 / 使用公司 must exist; a group-internal rent needs two different companies (a GmbH cannot rent to itself).
    The owner is never filled in silently here: the form proposes the rental company, the person decides."""
    for entity_id, label in ((owner_id, "所属公司"), (user_id, "使用公司")):
        if entity_id is not None and db.get(LegalEntity, entity_id) is None:
            raise HTTPException(422, f"{label}不存在，请在下拉里重新选择")
    if rent:
        if not owner_id or not user_id:
            raise HTTPException(422, "集团内部月租只在「所属公司」和「使用公司」都选了、且不是同一家时填写")
        if owner_id == user_id:
            raise HTTPException(422, "所属公司和使用公司是同一家：自己不能向自己收租，请把集团内部月租清空")
        if not start:
            raise HTTPException(422, "填了集团内部月租就必须填「开始使用（起租）」日期：租金从这一天起算，没有日期系统不知道从哪个月开始收")
    if start and end and end < start:
        raise HTTPException(422, "结束日期不能早于开始日期")


def _check_rent_terms_change(db: Session, row: AdminManagedAsset, merged) -> None:
    """所属公司 / 使用公司 / 集团内部月租 are read from this one row for every month (group.vehicle_rentals), so changing them in
    place rewrites the months already past or invoiced: the old user's invoiced month shows up again for the new user, the
    uninvoiced ones move to the new company or price. Once the row has counted for an earlier month (or is on an invoice) such a
    change goes through a new row: end this one the day before the handover, register the next one from the handover day
    (that month is then split by days). Before that — a row starting this month or later — it can still be corrected in place."""
    def terms(owner, user_, rent):
        return owner, user_, round(float(rent or 0), 2)
    old = terms(row.owner_entity_id, row.user_entity_id, row.intercompany_rent_monthly)
    new = terms(merged("owner_entity_id"), merged("user_entity_id"), merged("intercompany_rent_monthly"))
    if old == new:
        return
    from backend.services.group import asset_invoice_id
    month_start = business_date().replace(day=1)
    rented = lambda owner, user_, rent: bool(owner and user_ and owner != user_ and rent > 0)  # noqa: E731
    past = row.start_date is None or row.start_date < month_start
    invoice_id = asset_invoice_id(db, row.id)
    if invoice_id:
        reason = f"这项资产的租金已经开进发票 #{invoice_id}"
    elif rented(*old) and past:
        reason = f"这项资产已经按现在的所属 / 使用公司和月租算过 {month_start:%Y-%m} 之前的月份"
    elif rented(*new) and past and row.start_date and merged("start_date") == row.start_date:
        reason = (f"这项资产的「开始使用」是 {row.start_date:%d.%m.%Y}，在本月之前：直接改成集团内部收租，会把从那天起已经过去的月份"
                  "全部算成新的租金")
    else:
        return
    raise HTTPException(422, f"{reason}，不能直接改所属公司 / 使用公司 / 月租（会改写已经过去或已开票的月份）。车辆交接或调价请这样做："
                             "① 在这条记录把「结束（退租）」填成交接（调价）前一天、状态选「已结束」，保存；② 点「＋ 新建资产」再登记一条，选新的使用公司、填新的月租，"
                             "「开始使用（起租）」填交接当天。交接那个月系统按天拆开，分别算给两家")


def _check_rent_dates_change(db: Session, row: AdminManagedAsset, merged) -> None:
    """开始使用 / 结束（退租） decide which days of every month count (group.vehicle_rentals): a change that moves the days of a
    month whose rent of this asset is already on an invoice would make the statement disagree with that invoice, so it is
    refused like a change of 所属 / 使用公司 / 月租. Ending the row after the invoiced months (the handover way) stays allowed."""
    old, new = (row.start_date, row.end_date), (merged("start_date"), merged("end_date"))
    if old == new:
        return
    from backend.services.group import asset_billed_months

    def in_month(dates, first, last):  # the days of that month the row counts for, as vehicle_rentals takes them
        start, end = dates
        if start is None:  # no start date: never billed (vehicle_rentals)
            return None
        a_from, a_to = max(first, start), min(last, end or last)
        return (a_from, a_to) if a_from <= a_to else None

    for invoice_id, first, last in asset_billed_months(db, row.id):
        before, after = in_month(old, first, last), in_month(new, first, last)
        if before == after:
            continue
        shown = lambda span: f"{span[0]:%d.%m.}–{span[1]:%d.%m.%Y}" if span else "不计租"  # noqa: E731
        raise HTTPException(422, f"这项资产 {first:%m/%Y} 的租金已经开进发票 #{invoice_id}（{shown(before)}），这样改「开始使用」/「结束（退租）」"
                                 f"会把那个月变成 {shown(after)}，和发票对不上（会改写已开票的月份），不能直接改。车辆交接请把「结束（退租）」"
                                 "填在已开票的月份之后；日期确实填错了：草稿发票先在「财务中心 › 甲方账单」删掉，已开具的先作废（红字发票），改好日期再重新生成")


def _asset_audit_detail(row: AdminManagedAsset) -> str:
    if row.owner_entity_id and row.user_entity_id and row.owner_entity_id != row.user_entity_id:
        return f"{row.asset_type} 公司 {row.owner_entity_id}→{row.user_entity_id} 月租 {row.intercompany_rent_monthly or 0:.2f}"
    return row.asset_type


def _stage_for_new(request_type: str) -> str:
    return FLOW_STEPS[request_type][0]


def _role_for_stage(stage: str) -> Optional[str]:
    return STAGE_ROLE.get(stage)


def _validate_creator(request_type: str, role: str) -> None:
    allowed = {
        "material_requisition": {"wh", "admin"},
        "customer_collection": {"fin", "admin"},
        "company_info_change": {"mgr", "fin", "hr", "admin"},
        "price_change_notice": {"mgr", "admin"},
        "employee_warning": {"mgr", "admin"},
        "employee_termination": {"mgr", "admin"},
        "other_external_letter": {"mgr", "hr", "fin", "admin"},
        "advisor_consultation": {"wh", "mgr", "hr", "fin", "admin"},
    }[request_type]
    if role not in allowed:
        raise HTTPException(403, "当前角色不能发起此类流转")


def _creator_types(role: str) -> list[str]:
    if role == "admin":
        return list(FLOW_TYPES)
    allowed = {
        "wh": {"material_requisition", "advisor_consultation"},
        "mgr": {"company_info_change", "price_change_notice",
                "employee_warning", "employee_termination", "other_external_letter", "advisor_consultation"},
        "fin": {"customer_collection", "company_info_change", "other_external_letter", "advisor_consultation"},
        "hr": {"company_info_change", "other_external_letter", "advisor_consultation"},
    }.get(role, set())
    return [key for key in FLOW_TYPES if key in allowed]


@router.get("/workflow/meta")
def workflow_meta(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_flow_user(user)
    types = _creator_types(user.role)
    warehouses = db.scalars(select(Warehouse).where(Warehouse.status == "active").order_by(Warehouse.code)).all()
    if user.bound_warehouse:
        warehouses = [w for w in warehouses if w.code.upper() == user.bound_warehouse.upper()]
    if user.bound_zone:
        warehouses = [w for w in warehouses if w.zone == user.bound_zone]
    return {
        "types": {key: FLOW_TYPES[key] for key in types},
        "steps": FLOW_STEPS,
        "warehouses": [{"code": w.code, "name": w.name, "zone": w.zone} for w in warehouses],
        "today": datetime.now(ZoneInfo("Europe/Berlin")).date().isoformat(),
    }


@router.get("/workflow/requests")
def list_workflow_requests(
    status: Optional[str] = Query(None, max_length=24),
    request_type: Optional[str] = Query(None, max_length=40),
    limit: int = Query(200, ge=1, le=500),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _require_flow_user(user)
    stmt = select(AdminWorkflowRequest)
    if user.role != "admin":
        stmt = stmt.where(or_(
            AdminWorkflowRequest.requested_by == user.username,
            AdminWorkflowRequest.current_owner_role == user.role,
            AdminWorkflowRequest.current_owner_username == user.username,
            AdminWorkflowRequest.handlers_json.like("%" + json.dumps(user.username).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\"),
        ))
    if status:
        stmt = stmt.where(AdminWorkflowRequest.status == status)
    if request_type:
        if request_type not in FLOW_TYPES:
            raise HTTPException(400, "未知流转类型")
        stmt = stmt.where(AdminWorkflowRequest.request_type == request_type)
    stmt = stmt.order_by(
        case((AdminWorkflowRequest.due_date.is_(None), 1), else_=0),
        AdminWorkflowRequest.due_date.asc(), AdminWorkflowRequest.created_at.desc(),
    ).limit(limit)
    rows = [row for row in db.scalars(stmt).all() if _flow_can_view(row, user, db)]
    names = _handler_names(db, rows)
    return [_flow_dict(row, user, names=names) for row in rows]


@router.post("/workflow/requests", status_code=201)
def create_workflow_request(
    body: WorkflowCreate,
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _require_flow_user(user)
    _validate_creator(body.request_type, user.role)
    payload = body.model_dump(mode="json")
    old = existing_response(db, user.username, "admin-workspace.workflow.create", idempotency_key, payload)
    if old is not None:
        return old
    if body.related_employee_id is not None and db.get(Employee, body.related_employee_id) is None:
        raise HTTPException(404, "员工档案不存在")
    warehouse_code = None
    if body.request_type == "material_requisition":
        warehouse_code = _warehouse_scope(db, user, body.warehouse_code).code
        lines = body.details.get("lines")
        if not isinstance(lines, list) or not lines or len(lines) > 100:
            raise HTTPException(422, "物料申请至少填写 1 项，最多 100 项")
        for line in lines:
            if not isinstance(line, dict) or not str(line.get("name", "")).strip():
                raise HTTPException(422, "每一项物料都需要名称")
            try:
                if float(line.get("quantity", 0)) <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(422, "物料数量必须大于 0")
    if body.request_type in {"employee_warning", "employee_termination"} and body.related_employee_id is None:
        raise HTTPException(422, "员工文书必须关联员工档案")
    stage = _stage_for_new(body.request_type)
    handlers = _resolve_handlers(db, body.handlers, stage)
    row = AdminWorkflowRequest(
        request_no=f"ADM-{datetime.utcnow():%y%m%d}-{secrets.token_hex(3).upper()}",
        request_type=body.request_type,
        source_module={"wh": "warehouse", "mgr": "operations", "fin": "finance", "hr": "hr", "admin": "admin"}[user.role],
        title=body.title.strip(), summary=body.summary.strip() if body.summary else None,
        details_json=json.dumps(body.details, ensure_ascii=False, default=str),
        related_employee_id=body.related_employee_id, warehouse_code=warehouse_code or body.warehouse_code,
        due_date=body.due_date, priority=body.priority, status="open", current_stage=stage,
        current_owner_role=_role_for_stage(stage), requested_by=user.username,
        idempotency_key=idempotency_key,
    )
    _set_handlers(row, handlers)
    db.add(row)
    db.flush()
    _event(db, row, user, "created", None, stage, "建立流转申请")
    _notify(db, user, row.current_owner_role, row, "新申请已提交，请按流程处理")
    response = _flow_dict(row, user, [], names=_handler_names(db, [row]))
    record_response(db, user.username, "admin-workspace.workflow.create", idempotency_key, payload, response)
    db.commit()
    return response


@router.get("/workflow/requests/{request_id}")
def get_workflow_request(request_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_flow_user(user)
    row = db.get(AdminWorkflowRequest, request_id)
    if row is None or not _flow_can_view(row, user, db):
        raise HTTPException(404, "流转申请不存在")
    events = db.scalars(select(AdminWorkflowEvent).where(
        AdminWorkflowEvent.request_id == row.id
    ).order_by(AdminWorkflowEvent.created_at.desc(), AdminWorkflowEvent.id.desc()).limit(200)).all()
    return _flow_dict(row, user, events, names=_handler_names(db, [row]))


@router.post("/workflow/requests/{request_id}/transition")
def transition_workflow_request(
    request_id: int, body: WorkflowTransition,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _require_flow_user(user)
    row = db.get(AdminWorkflowRequest, request_id)
    if row is None or not _flow_can_view(row, user, db):
        raise HTTPException(404, "流转申请不存在")
    actions = _allowed_actions(row, user)
    if body.action not in actions:
        raise HTTPException(403, "当前阶段或账号不能执行此操作")
    old_stage = row.current_stage
    if body.action in {"return", "reject"}:
        row.status = "returned" if body.action == "return" else "rejected"
        row.current_stage = body.action
        row.current_owner_role = None
        _clear_handlers(row)
    elif body.action == "save_draft":
        if body.document_subject is not None:
            row.document_subject = body.document_subject.strip() or None
        if body.document_body is not None:
            row.document_body = body.document_body.strip() or None
    elif body.action == "send":
        subject = (body.document_subject if body.document_subject is not None else row.document_subject) or ""
        content = (body.document_body if body.document_body is not None else row.document_body) or ""
        recipient = (body.recipient if body.recipient is not None else row.recipient) or ""
        if not subject.strip() or not content.strip():
            raise HTTPException(422, "发出前必须填写文书主题和正文")
        if not recipient.strip():
            raise HTTPException(422, "登记发出前必须填写收件方")
        row.document_subject = subject.strip()
        row.document_body = content.strip()
        row.recipient = recipient.strip()
        row.sent_at = datetime.utcnow()
        row.current_stage = "sent"
        row.status = "completed"
        row.current_owner_role = None
        _clear_handlers(row)
    elif body.action == "complete":
        row.current_stage = "completed"
        row.status = "completed"
        row.current_owner_role = None
        _clear_handlers(row)
    else:
        next_stage = _next_stage(row)
        if next_stage is None:
            raise HTTPException(409, "当前阶段没有后续审批步骤")
        if row.current_stage == "regional_review" and body.action != "approve":
            raise HTTPException(422, "大区审批须先确认通过")
        if row.current_stage == "operations_forward" and body.action != "forward":
            raise HTTPException(422, "运营端须执行转交行政")
        if row.current_stage not in {"regional_review", "operations_forward"} and body.action != "approve":
            raise HTTPException(422, "当前阶段须审批通过后再流转")
        handlers = _resolve_handlers(db, body.handlers, next_stage)
        row.current_stage = next_stage
        row.current_owner_role = _role_for_stage(next_stage)
        row.status = "in_progress"
        _set_handlers(row, handlers)
    row.updated_at = datetime.utcnow()
    _event(db, row, user, body.action, old_stage, row.current_stage, body.note)
    _notify(db, user, row.current_owner_role, row, f"上一步已由{_actor(user)}处理：{body.action}")
    if body.action in {"return", "reject"}:
        _notify_requester(db, user, row, "流程已退回" if body.action == "return" else "流程已驳回")
    elif body.action == "complete" and row.request_type == "advisor_consultation":
        # the person who asked gets the advisor's answer as recorded by 行政
        _notify_requester(db, user, row, "行政已对接顾问并答复：" + ((body.note or "").strip() or "请查看流转记录"))
    db.commit()
    db.refresh(row)
    return _flow_dict(row, user, names=_handler_names(db, [row]))


@router.get("/workflow/requests/{request_id}/events")
def workflow_events(request_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_flow_user(user)
    row = db.get(AdminWorkflowRequest, request_id)
    if row is None or not _flow_can_view(row, user, db):
        raise HTTPException(404, "流转申请不存在")
    events = db.scalars(select(AdminWorkflowEvent).where(
        AdminWorkflowEvent.request_id == row.id
    ).order_by(AdminWorkflowEvent.created_at.desc(), AdminWorkflowEvent.id.desc()).limit(200)).all()
    return _flow_dict(row, user, events)["events"]


@router.post("/workflow/requests/{request_id}/attachments", status_code=201)
async def add_workflow_attachment(
    request_id: int, file: UploadFile = File(...), label: Optional[str] = Query(None, max_length=200),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _require_flow_user(user)
    row = db.get(AdminWorkflowRequest, request_id)
    if row is None or not _flow_can_view(row, user, db):
        raise HTTPException(404, "流转申请不存在")
    blob = await store_upload(db, file, _actor(user))
    link = AdminWorkflowAttachment(
        request_id=row.id, file_id=blob.id,
        label=label.strip()[:200] if label and label.strip() else None, uploaded_by=_actor(user),
    )
    db.add(link)
    db.add(AuditLog(username=user.username, user_display=user.display_name,
                    action="admin_flow_attachment", target_table="admin_workflow_requests",
                    target_id=str(row.id), detail="添加流转附件"))
    db.commit()
    db.refresh(link)
    return {**(blob_meta(blob) or {}), "id": link.id, "file_id": blob.id, "label": link.label}


@router.get("/workflow/requests/{request_id}/attachments")
def list_workflow_attachments(
    request_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _require_flow_user(user)
    row = db.get(AdminWorkflowRequest, request_id)
    if row is None or not _flow_can_view(row, user, db):
        raise HTTPException(404, "流转申请不存在")
    links = db.scalars(select(AdminWorkflowAttachment).where(
        AdminWorkflowAttachment.request_id == request_id,
        AdminWorkflowAttachment.is_deleted.is_(False),
    ).order_by(AdminWorkflowAttachment.created_at.desc())).all()
    result = []
    for link in links:
        blob = db.get(FileBlob, link.file_id)
        if blob is not None:
            result.append({**(blob_meta(blob) or {}), "id": link.id, "file_id": blob.id, "label": link.label,
                           "uploaded_by": link.uploaded_by, "created_at": link.created_at})
    return result


@router.get("/workflow/requests/{request_id}/attachments/{attachment_id}/file")
def get_workflow_attachment(
    request_id: int, attachment_id: int, inline: bool = False,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _require_flow_user(user)
    row = db.get(AdminWorkflowRequest, request_id)
    if row is None or not _flow_can_view(row, user, db):
        raise HTTPException(404, "流转申请不存在")
    link = db.scalar(select(AdminWorkflowAttachment).where(
        AdminWorkflowAttachment.id == attachment_id, AdminWorkflowAttachment.request_id == request_id,
        AdminWorkflowAttachment.is_deleted.is_(False),
    ))
    if link is None:
        raise HTTPException(404, "附件不存在")
    blob = db.get(FileBlob, link.file_id)
    if blob is None:
        raise HTTPException(404, "文件不存在")
    return file_response(blob, inline=inline)


@router.get("/assets")
def list_assets(
    asset_type: Optional[str] = Query(None), q: Optional[str] = Query(None, max_length=150),
    owner_entity_id: Optional[int] = Query(None, ge=1), user_entity_id: Optional[int] = Query(None, ge=1),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(403, "仅管理员可访问公司资产台账")
    stmt = select(AdminManagedAsset)
    if asset_type:
        if asset_type not in ASSET_TYPES:
            raise HTTPException(400, "未知资产类别")
        stmt = stmt.where(AdminManagedAsset.asset_type == asset_type)
    if owner_entity_id:
        stmt = stmt.where(AdminManagedAsset.owner_entity_id == owner_entity_id)
    if user_entity_id:
        stmt = stmt.where(AdminManagedAsset.user_entity_id == user_entity_id)
    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(or_(AdminManagedAsset.name.ilike(needle), AdminManagedAsset.asset_code.ilike(needle),
                              AdminManagedAsset.provider.ilike(needle), AdminManagedAsset.warehouse_code.ilike(needle)))
    stmt = stmt.order_by(case((AdminManagedAsset.next_action_date.is_(None), 1), else_=0),
                         AdminManagedAsset.next_action_date.asc(), AdminManagedAsset.name.asc()).limit(500)
    return [_asset_dict(row) for row in db.scalars(stmt).all()]


@router.post("/assets", status_code=201)
def create_asset(body: AssetCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "仅管理员可维护公司资产")
    _check_asset_terms(db, body.owner_entity_id, body.user_entity_id, body.intercompany_rent_monthly, body.start_date, body.end_date)
    row = AdminManagedAsset(
        **{**body.model_dump(exclude={"details"}), "details_json": json.dumps(body.details, ensure_ascii=False)},
        created_by=_actor(user),
    )
    db.add(row)
    db.flush()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="admin_asset_create",
                    target_table="admin_managed_assets", target_id=str(row.id), detail=_asset_audit_detail(row)))
    db.commit()
    db.refresh(row)
    return _asset_dict(row)


@router.put("/assets/{asset_id}")
def update_asset(asset_id: int, body: AssetUpdate,
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "仅管理员可维护公司资产")
    row = db.get(AdminManagedAsset, asset_id)
    if row is None:
        raise HTTPException(404, "资产档案不存在")
    changes = body.model_dump(exclude_unset=True)
    merged = lambda k: changes[k] if k in changes else getattr(row, k)  # noqa: E731 — the state after this update
    _check_asset_terms(db, merged("owner_entity_id"), merged("user_entity_id"), merged("intercompany_rent_monthly"),
                       merged("start_date"), merged("end_date"))
    _check_rent_terms_change(db, row, merged)
    _check_rent_dates_change(db, row, merged)
    for key, value in changes.items():
        if key == "details":
            row.details_json = json.dumps(value or {}, ensure_ascii=False)
        elif key == "name" and value is not None:
            row.name = value.strip()
        else:
            setattr(row, key, value)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="admin_asset_update",
                    target_table="admin_managed_assets", target_id=str(row.id), detail=_asset_audit_detail(row)))
    db.commit()
    db.refresh(row)
    return _asset_dict(row)
