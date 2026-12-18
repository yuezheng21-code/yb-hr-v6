"""One reviewed instruction per source and delivery scope. Advisory only for client-pushed jobs."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator
from sqlalchemy import Integer, String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.database import Base, get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.operation import IngestSource
from backend.models.personnel import SopDocument
from backend.models.user import User
from backend.services import sop_revisions as sr
from backend.services.access import business_date, effective_warehouse_codes, require_warehouse_scope

router = APIRouter(prefix="/api/v1/personnel/freight", tags=["freight training"])
ROLES = [
    "worker",
    "team_leader",
    "wh",
    "sup",
    "warehouse_manager",
    "regional_manager",
    "operations_director",
    "admin",
    "hr",
    "mgr",
]
CHECKS = {
    "po": "采购单",
    "asn": "送货通知",
    "fc": "目的仓",
    "shipment": "货件号",
    "booking": "预约",
    "tracking": "指定运单",
    "package": "平台包裹",
    "items": "订单行",
    "return_no": "退货追踪号",
    "return_carrier": "退货承运商",
    "pallet": "托盘标",
    "delivery": "送仓指令",
    "label": "面单",
}
LIMITS = {
    "max_weight_g": "实重上限 g",
    "max_billable_weight_g": "计费重上限 g",
    "max_length_mm": "长边 mm",
    "max_width_mm": "中边 mm",
    "max_height_mm": "短边 mm",
    "max_girth_mm": "围长 mm",
    "dim_weight_divisor": "体积除数",
    "billable_rounding_g": "计费进位 g",
    "cutoff_time": "截单时间",
    "countries": "目的国",
    "include_zip": "可达邮编前缀",
    "exclude_zip": "排除邮编前缀",
    "label_mode": "出单方式",
    "hazmat": "危险品渠道授权",
}
MARKER = "【物流提示】"


class Manual(Base):
    __tablename__ = "freight_training"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    warehouse: Mapped[str] = mapped_column(String(10), index=True)
    source_id: Mapped[int] = mapped_column(Integer, index=True)
    sop_id: Mapped[int] = mapped_column(Integer, unique=True)
    quarter: Mapped[str] = mapped_column(String(8))
    revision: Mapped[int] = mapped_column(Integer)
    packet: Mapped[str] = mapped_column(Text)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Packet(Model):
    format: Literal["freight-v1"]
    program: str = Field(pattern=r"^[a-z0-9_]{2,40}$")
    name: str = Field(min_length=2, max_length=140)
    mode: Literal["inbound", "seller", "platform", "external"]
    site: str = Field(max_length=10)
    fc: str = Field(max_length=60)
    channel: str = Field(max_length=60)
    carrier: str = Field(max_length=60)
    version: int = Field(ge=1)
    source: str = Field(max_length=500)
    effective: date
    review: date
    enabled: StrictBool
    tip: str = Field(min_length=2, max_length=500)
    instruction: str = Field(min_length=5, max_length=2500)
    change: str = Field(min_length=3, max_length=400)
    checks: dict[str, str]
    limits: dict[str, int | str | bool]

    @model_validator(mode="after")
    def safe(self):
        if not self.source.startswith("REF:"):
            u = urlsplit(self.source)
            if u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise ValueError("依据须使用无参数 HTTPS 链接或 REF:文件编号")
        if set(self.checks) - CHECKS.keys() or set(self.limits) - LIMITS.keys():
            raise ValueError("不支持的核验项目")
        for k, v in self.limits.items():
            if k.endswith(("_mm", "_g", "_divisor")):
                if type(v) != int or not 0 <= v <= 10**8:
                    raise ValueError("渠道限值有误")
            elif k == "hazmat":
                if type(v) != bool:
                    raise ValueError("危险品授权值有误")
            elif not isinstance(v, str) or len(v) > 500:
                raise ValueError("渠道字段有误")
        return self


class Review(Model):
    source_id: int
    packet: Packet
    previous: int = Field(ge=0)
    note: str = Field(min_length=4, max_length=480)
    exercise: str = Field(min_length=5, max_length=500)
    answer: str = Field(min_length=5, max_length=600)
    quarter: str


def period(day):
    return f"{day.year}-Q{1 + (day.month - 1) // 3}"


def editor(user):
    if user.role not in {"admin", "mgr", "hr"}:
        raise HTTPException(403, "无培训维护权限")


def valid_source(src):
    return src and src.enabled and src.default_warehouse and "ops:write" in (src.scopes or "ops:write").split(",")


def identity(sid, wh, p):
    return hashlib.sha256(json.dumps([sid, wh, p.program, p.site, p.fc, p.channel]).encode()).hexdigest()


def carrier_lesson(carrier):
    company = carrier.upper().strip().split(" ")[0]
    return {
        "DHL": "核对包裹外形、包装材料和突起物，检查是否须按 Sperrgut 处理。确认合同开通了相应服务。",
        "DPD": "量取最长边和另外两边，按长加两倍宽高之和计算 Gurtmaß。区分上门揽收与网点交寄。",
        "UPS": "核对实重、尺寸和计费重，检查重件标识、额外处理及超大件条件。",
        "GLS": "先核对收件国、合同产品与可组合的附加服务，再核对包装和交接方式。",
    }.get(company, "核对具体承运商、产品与服务地区。卡派须检查预约、托盘、装车顺序和签收要求。")


def content(b, wh):
    p = b.packet
    limits = "\n".join(
        f"{LIMITS[k]} · {('是' if v else '否') if isinstance(v, bool) else v}"
        for k, v in p.limits.items()
        if isinstance(v, bool) or v
    )
    required = "、".join(CHECKS[k] for k in p.checks) or "核对甲方工单"
    steps = [
        ("核对作业范围", p.tip, "核对站点、业务类型、目的仓，避免跨货件混装。", required),
        (
            "逐项执行" if p.enabled else "渠道已暂停，联系主管核验",
            p.instruction,
            required,
            "在甲方系统保留核验记录",
        ),
        (
            "承运商与交接",
            carrier_lesson(p.carrier) + "\n" + (limits or "按实际渠道核验面单、重量、尺寸和末班交接。"),
            "未列明的限制应查当期合同。核对平台面单，避免重复购标。",
            "按甲方流程保存交接凭证",
        ),
        (
            "异常处理",
            "发现箱标不符、超限或预约变更，标明异常并请主管向甲方核实。HR 提示不代表已获放行。",
            "不自行换标、换渠道或改写甲方工单。",
            "在甲方系统记录处理结论",
        ),
        ("班前情景练习", b.exercise, b.answer, "班组长复述确认，员工完成学习签收"),
    ]
    scope = " · ".join(filter(None, [wh, p.name, p.site, p.fc, p.channel, p.carrier]))
    intro = f"{b.quarter} ｜ {scope}\n依据 {p.source} · v{p.version} · {p.effective} 生效 · {p.review} 复核\n规则变更 · {p.change}\n本期培训 · {b.note}"
    return json.dumps(
        dict(
            format="shenyisop-v1",
            intro=intro,
            audience_roles=ROLES,
            steps=[
                dict(key=f"step-{i}", title=t, instruction=a, check=c, evidence=e)
                for i, (t, a, c, e) in enumerate(steps)
            ],
        ),
        ensure_ascii=False,
    )


@router.get("")
def dashboard(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    editor(user)
    day = business_date()
    allowed = effective_warehouse_codes(db, user)
    sources = {
        s.id: (s.default_warehouse.strip().upper(), s.name)
        for s in db.scalars(select(IngestSource))
        if valid_source(s) and (allowed is None or s.default_warehouse.strip().upper() in allowed)
    }
    rows = []
    for r in db.scalars(select(Manual).where(Manual.source_id.in_(sources))):
        if r.warehouse != sources[r.source_id][0]:
            continue
        p = Packet.model_validate_json(r.packet)
        s = db.get(SopDocument, r.sop_id)
        rev = sr.current_revision(db, r.sop_id)
        state = (
            "需重新核验"
            if not s or not s.is_active or not rev or rev.revision_no != r.revision or p.review <= day
            else ("待季更" if r.quarter != period(day) else "本季已更新")
        )
        rows.append(
            dict(
                source_id=r.source_id,
                sop_id=r.sop_id,
                packet=p,
                quarter=r.quarter,
                previous=r.revision,
                state=state,
            )
        )
    return dict(
        quarter=period(day), sources=[dict(id=k, warehouse=v[0], name=v[1]) for k, v in sources.items()], rows=rows
    )


@router.post("", status_code=201)
def publish(body: Review, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    editor(user)
    p = body.packet
    day = business_date()
    src = db.get(IngestSource, body.source_id)
    if not valid_source(src):
        raise HTTPException(422, "请选择已启用的甲方推单源")
    wh = require_warehouse_scope(db, user, src.default_warehouse)
    if body.quarter != period(day) or not p.effective <= day < p.review:
        raise HTTPException(409, "当前季度或规则有效期不符，请重新核验")
    key = identity(src.id, wh, p)
    row = db.scalar(select(Manual).where(Manual.key == key).with_for_update())
    if (row.revision if row else 0) != body.previous:
        raise HTTPException(409, "手册已有新版本，请刷新")
    if row:
        old = Packet.model_validate_json(row.packet)
        if p.version < old.version or (p.version == old.version and p != old):
            raise HTTPException(409, "请导入更新版本，不能覆盖同版依据")
        s = db.scalar(select(SopDocument).where(SopDocument.id == row.sop_id).with_for_update())
        rev = sr.current_revision(db, row.sop_id)
        if (
            not s
            or not s.is_active
            or not rev
            or rev.revision_no != row.revision
            or sr.draft_hash(db, s) != rev.content_sha256
            or sr.binding_count(db, s.id)
        ):
            raise HTTPException(409, "SOP 有独立修订、草稿、停用或岗位绑定，请先核对")
    else:
        s = SopDocument(
            title=("物流培训 · " + " · ".join(filter(None, [p.name, p.site, p.fc, p.channel, wh])))[:200],
            category="process",
            language="zh",
            warehouse_code=wh,
            code="LOG-" + key[:16].upper(),
            required=False,
            is_active=True,
            created_by=user.username,
        )
        db.add(s)
        db.flush()
        row = Manual(key=key, warehouse=wh, source_id=src.id, sop_id=s.id)
    s.description = f"{body.quarter} · 培训专用 · 不控制甲方派单"
    s.content = content(body, wh)
    try:
        rev = sr.publish(db, s, user.display_name or user.username, "major", body.note)
        row.quarter, row.revision, row.packet = body.quarter, rev.revision_no, p.model_dump_json()
        db.add(row)
        db.add(
            AuditLog(
                username=user.username,
                user_display=user.display_name or user.username,
                action="freight_training_published",
                target_table="sop_documents",
                target_id=str(s.id),
                detail=f"{wh} · {row.quarter} · {p.program} v{p.version} · {rev.content_sha256}",
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "发布冲突，请刷新")
    return dict(sop_id=s.id, revision=row.revision, quarter=row.quarter)


class Signals(Model):
    stage: Literal["pick", "pack", "handover"] = "pack"
    program: str = Field(pattern=r"^[a-z0-9_]{2,40}$")
    site: str = Field(default="", max_length=10)
    fc: str = Field(default="", max_length=60)
    channel: str = Field(default="", max_length=60)
    carrier: str = Field(default="", max_length=60)
    checked: list[str] = Field(default_factory=list, max_length=20)
    weight_g: int | None = Field(default=None, ge=1, le=10**8)
    dimensions_mm: list[int] | None = Field(default=None, min_length=3, max_length=3)
    hazmat: StrictBool | None = None
    reused_label: StrictBool | None = None
    alerts: list[Literal["cutoff", "label", "booking", "postcode", "oversize", "customs", "changed"]] = Field(
        default_factory=list, max_length=10
    )


def risk(raw, manuals, day):
    # Only emit fixed local labels. Bad/unknown optional metadata must not reject a valid job.
    try:
        f = Signals.model_validate(raw)
    except (ValidationError, ValueError, TypeError):
        return "物流信息格式异常，请向甲方核对"
    labels = {
        "cutoff": "可能错过截单",
        "label": "面单异常",
        "booking": "预约异常",
        "postcode": "邮编覆盖异常",
        "oversize": "尺寸异常",
        "customs": "关务待核验",
        "changed": "甲方规则已变更",
    }
    issues = [labels[k] for k in f.alerts]
    matches = [
        (r, p)
        for r, p in manuals
        if p.program == f.program
        and (not p.site or p.site == f.site)
        and (not p.fc or p.fc == f.fc)
        and (not p.channel or p.channel == f.channel)
    ]
    if not any(p.channel for _, p in matches):
        issues.append("未匹配渠道培训，请核对站点、仓点和渠道")
    for row, p in matches:
        if row.quarter != period(day):
            issues.append("季度教材待更新")
        if day >= p.review or day < p.effective:
            issues.append("依据待复核")
        if not p.enabled:
            issues.append("渠道或业务已暂停")
        if p.mode == "external":
            issues.append("外部履约，核实重复作业风险")
        if f.stage != "pick" and p.mode == "platform" and f.reused_label is not True:
            issues.append("请核对平台面单，避免重复购标")
        if p.carrier and p.carrier.casefold() != f.carrier.casefold():
            issues.append("承运商缺失或不符")
        for k in p.checks:
            if not f.fc if k == "fc" else k not in f.checked:
                issues.append(CHECKS[k] + "待核对")
        x = p.limits
        if not p.channel or f.stage == "pick":
            continue
        if f.hazmat and not x.get("hazmat"):
            issues.append("危险品渠道授权待核对")
        if x.get("max_weight_g") and (not f.weight_g or f.weight_g > x["max_weight_g"]):
            issues.append("实重超限" if f.weight_g else "实重未提供")
        dims = f.dimensions_mm
        if dims and min(dims) > 0:
            a, b, c = sorted(dims, reverse=True)
            if any(
                x.get(k) and v > x[k]
                for k, v in zip(
                    ("max_length_mm", "max_width_mm", "max_height_mm", "max_girth_mm"), (a, b, c, a + 2 * (b + c))
                )
            ):
                issues.append("尺寸或围长超限")
            if x.get("max_billable_weight_g") and f.weight_g:
                div = x.get("dim_weight_divisor")
                wt = max(f.weight_g, (a * b * c + div - 1) // div if div else 0)
                step = x.get("billable_rounding_g") or 1
                if ((wt + step - 1) // step) * step > x["max_billable_weight_g"]:
                    issues.append("计费重超限")
        elif any(x.get(k) for k in x if k.endswith("_mm")) or x.get("dim_weight_divisor"):
            issues.append("外箱尺寸待核对")
    return "、".join(dict.fromkeys(issues))


def load_manuals(db, source_id, wh):
    return [
        (row, Packet.model_validate_json(row.packet))
        for row in db.scalars(select(Manual).where(Manual.source_id == source_id, Manual.warehouse == wh))
    ]


def visible(db, user, rev):
    if not (rev.sop_code or "").startswith("LOG-") or not db.scalar(
        select(Manual.key).where(Manual.sop_id == rev.sop_id)
    ):
        return True
    from backend.services.access import site_warehouse_codes
    from backend.models.employee import Employee
    from backend.services.sites import sites_on

    if user.role == "worker":
        emp = db.scalar(select(Employee).where(Employee.user_id == user.id))
        return bool(emp and rev.warehouse_code in sites_on(db, emp, business_date()))
    scope = site_warehouse_codes(db, user)
    return scope is None or rev.warehouse_code in scope
