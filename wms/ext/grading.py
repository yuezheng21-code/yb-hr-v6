"""等级标准 (grading standards) for returned units: docs/逆向处理与售后维修专项方案.md 2.3, 3.1, 3.2 (W2).

A standard is kept per tenant and scope: client_code '' = any client, work_package_code '' = any work package; the most
specific current version applies (client + package > client > package > default). A standard is never changed in place:
saving an edit adds version + 1 and keeps the old row (current = False), so every unit keeps the version it was handled
with (ReturnUnit.grade_standard_id / grade_standard_version are pinned when the unit is registered).

What a standard holds (content_json, DEFAULT_CONTENT is the template we seed for every warehouse; customers override it
per client / work package — owner decision 2026-11: we set sensible defaults, the customer may replace them):
  grades            [{code, name, appearance, function, packaging, default_disposition, allowed_dispositions, sellable,
                      function_ok_required}] — A–D from 3.1. A is 「A 完好可售」, never 「全新」 (an opened return sold as new is
                      a UWG risk); C and D are never sellable and can never be restocked (rule kept from ext/returns.py).
  channels          use state → {channel, label}: the sales channel follows the use state, not the letter
                      (sealed → new, opened_unused → open box / B-Ware without a warranty cut, used → used grades,
                      refurbished → refurbished). Only 'sealed' may map to the 'new' channel.
  required_photos   photo kinds per step, enforced server-side (ext/return_units.py)
  approval_required dispositions that wait for the client's approver; destroy and parts_harvest always do
  test_rule         when the R05a function test is required: category / value / return reason; sealed units are not tested
  video_value_threshold_minor   opened units at or above this value need an unboxing video (0 = never)
Repair depth is module swap only (owner decision 2026-11): the 'repair' disposition only queues the unit for a module-swap
repair; no component-level repair and no electronic fault diagnosis (R05b)."""
from __future__ import annotations

import copy
import json
from typing import Any, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from main import User, current_user, db_session, require_roles, utcnow
from ext.common import as_dict, bad
from ext.models import GradeStandard

router = APIRouter(prefix="/api/v2", tags=["wms grading standards"])

DISPOSITIONS = {
    "restock": "重新上架（原 SKU 可售）", "repack_relabel": "换标重包后上架", "refurbish": "翻新（清洁 / 外观）后重新分级",
    "repair": "维修（只换模块）", "b_stock": "B 品（开封品 / 二手渠道）", "parts_harvest": "拆件（要客户批准）",
    "rtv": "退回供应商", "liquidation": "清货", "donation": "捐赠", "recycle": "回收（WEEE / 电池回收）",
    "destroy": "销毁（要客户批准）", "return_to_client": "退回货主", "quarantine": "隔离待定"}
SELLABLE_DISPOSITIONS = ("restock", "repack_relabel", "b_stock")          # sold as working goods
LEAVING_DISPOSITIONS = ("rtv", "return_to_client", "liquidation", "donation", "recycle", "destroy", "parts_harvest")
ALWAYS_APPROVAL = ("destroy", "parts_harvest")                           # never without the client's approver
NEVER_SELLABLE_GRADES = ("C", "D")
USE_STATES = {"sealed": "未开封", "opened_unused": "开封未使用", "used": "已使用", "refurbished": "已翻新"}
LOCK_STATES = {"none": "无锁", "activation_lock": "激活锁（iCloud）", "frp": "Google FRP", "mdm": "MDM 管理锁",
               "blacklist": "黑名单", "unknown": "未查"}
LOCKED = ("activation_lock", "frp", "mdm", "blacklist")
FUNCTION_RESULTS = {"untested": "未测", "pass": "通过", "ntf": "NTF（未发现故障）", "fail": "不通过"}
BATTERY_STATES = {"none": "没有电池", "ok": "电池正常", "damaged": "电池损坏", "swollen": "电池鼓包"}
BATTERY_STOP = ("damaged", "swollen")
DATA_STATES = {"no_storage": "没有存储", "pending_wipe": "待擦除", "wiped": "已擦除（有证书）", "media_destroyed": "存储已销毁"}
CATEGORIES = {"phone": "手机", "computer": "电脑", "tablet": "平板", "small_appliance": "小家电", "tv_monitor": "电视 / 显示器",
              "power_bank": "移动电源", "audio": "音频设备", "wearable": "穿戴设备", "game_console": "游戏机",
              "electronics": "其他电子产品", "apparel": "服装鞋包", "home": "家居", "other": "其他"}
RETURN_REASONS = {"defective": "有故障 / 坏了", "not_working": "不工作", "damaged": "运输损坏", "wrong_item": "发错货",
                  "not_as_described": "与描述不符", "no_longer_needed": "不想要了（撤回）", "other": "其他"}
PROCESS_ACTIONS = {"relabel": "换标", "repack": "重新包装", "clean": "清洁 / 外观翻新"}
PHOTO_STEPS = ("receive", "inspect", "inspect_if_serial", "inspect_if_defect", "test", "grade", "battery")

_SELLABLE_A = ["restock", "repack_relabel", "b_stock", "rtv", "return_to_client", "liquidation", "donation", "quarantine"]
DEFAULT_CONTENT: dict = {
    "grades": [
        {"code": "A", "name": "A 完好可售", "appearance": "没有使用痕迹", "function": "正常（测过，或未开封不用测）",
         "packaging": "原包装完好或只有轻微破损；配件齐全", "default_disposition": "restock",
         "allowed_dispositions": _SELLABLE_A, "sellable": True, "function_ok_required": True},
        {"code": "B", "name": "B 处理后可卖", "appearance": "轻微痕迹", "function": "正常",
         "packaging": "包装破损或缺小配件；要重新包装、换标或清洁", "default_disposition": "repack_relabel",
         "allowed_dispositions": ["repack_relabel", "restock", "b_stock", "refurbish", "rtv", "return_to_client", "liquidation",
                                  "donation", "quarantine"], "sellable": True, "function_ok_required": True},
        {"code": "C", "name": "C 要翻新或维修", "appearance": "明显痕迹", "function": "有故障但能修（只换模块），或者要翻新",
         "packaging": "不限", "default_disposition": "refurbish",
         "allowed_dispositions": ["refurbish", "repair", "liquidation", "rtv", "return_to_client", "parts_harvest", "recycle",
                                  "quarantine"], "sellable": False, "function_ok_required": False},
        {"code": "D", "name": "D 不可修 / 报废 / 拆件", "appearance": "严重损坏",
         "function": "修不好、修不划算，或者有安全风险（例如进液、电池损坏）", "packaging": "不限", "default_disposition": "recycle",
         "allowed_dispositions": ["parts_harvest", "recycle", "destroy", "rtv", "return_to_client", "quarantine"],
         "sellable": False, "function_ok_required": False}],
    "channels": {
        "sealed": {"channel": "new", "label": "新品（未开封）"},
        "opened_unused": {"channel": "open_box", "label": "开封品 / B-Ware（开封未使用，不得缩短保修期）"},
        "used": {"channel": "used", "label": "二手成色（缩短保修期须事先单独、明确告知，§ 476 Abs. 2 BGB）"},
        "refurbished": {"channel": "refurbished", "label": "翻新品渠道"}},
    "required_photos": {
        "receive": ["outer_box", "parcel_seal"],
        "inspect": ["contents"], "inspect_if_serial": ["serial_plate"], "inspect_if_defect": ["defect"],
        "test": ["test_record"], "grade": [], "battery": ["battery"],
        "process": {"relabel": [], "repack": ["packed"], "clean": []},
        "release": {"destroy": ["destruction"], "recycle": ["destruction"]}},
    "approval_required": ["destroy", "parts_harvest", "recycle", "donation"],
    "test_rule": {"categories": ["phone", "computer", "tablet", "small_appliance", "tv_monitor", "power_bank", "audio",
                                 "wearable", "game_console", "electronics"],
                  "value_threshold_minor": 0, "reasons": ["defective", "not_working", "damaged"], "skip_sealed": True},
    "video_value_threshold_minor": 50000,
}
DEFAULT_NAME = "默认等级标准（A–D，专项方案 3.1）"


def _photo_kinds() -> set[str]:
    from ext.photos import KINDS, VIDEO_KINDS
    return set(KINDS) | set(VIDEO_KINDS)


# ── content validation ───────────────────────────────────────────────────────

class GradeDef(BaseModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9+]{0,3}$")
    name: str = Field(min_length=1, max_length=40)
    appearance: str = Field(default="", max_length=200)
    function: str = Field(default="", max_length=200)
    packaging: str = Field(default="", max_length=200)
    default_disposition: str
    allowed_dispositions: list[str] = Field(min_length=1, max_length=len(DISPOSITIONS))
    sellable: bool = False
    function_ok_required: bool = False

    @model_validator(mode="after")
    def _rules(self):
        if "全新" in self.name:
            raise ValueError(f"等级 {self.code} 的名称不能写「全新」：开封的退货不能当新品卖（UWG 风险），未开封的由「使用状态」走新品渠道")
        unknown = [d for d in self.allowed_dispositions + [self.default_disposition] if d not in DISPOSITIONS]
        if unknown:
            raise ValueError(f"等级 {self.code}：不认识的处置 {', '.join(unknown)}")
        if self.code in NEVER_SELLABLE_GRADES:
            self.sellable = False
        if not self.sellable:
            wrong = [d for d in self.allowed_dispositions + [self.default_disposition] if d in SELLABLE_DISPOSITIONS]
            if wrong:
                raise ValueError(f"等级 {self.code} 不可售，不能选 {'、'.join(DISPOSITIONS[d] for d in wrong)}（C / D 永远不能重新上架）")
        if self.default_disposition not in self.allowed_dispositions:
            raise ValueError(f"等级 {self.code}：默认处置要在允许的处置里")
        self.allowed_dispositions = list(dict.fromkeys(self.allowed_dispositions))
        return self


class ChannelDef(BaseModel):
    channel: str = Field(pattern=r"^[a-z_]{2,20}$")
    label: str = Field(min_length=1, max_length=120)


class FunctionTestRule(BaseModel):
    categories: list[str] = Field(default_factory=list, max_length=50)
    value_threshold_minor: int = Field(default=0, ge=0, le=100_000_000)
    reasons: list[str] = Field(default_factory=list, max_length=20)
    skip_sealed: bool = True


class StandardContent(BaseModel):
    grades: list[GradeDef] = Field(min_length=1, max_length=10)
    channels: dict[str, ChannelDef]
    required_photos: dict[str, Any] = Field(default_factory=dict)
    approval_required: list[str] = Field(default_factory=list, max_length=len(DISPOSITIONS))
    test_rule: FunctionTestRule = Field(default_factory=FunctionTestRule)
    video_value_threshold_minor: int = Field(default=0, ge=0, le=100_000_000)

    @field_validator("grades")
    @classmethod
    def _unique(cls, v):
        codes = [g.code for g in v]
        if len(set(codes)) != len(codes):
            raise ValueError("等级代码不能重复")
        return v

    @field_validator("channels")
    @classmethod
    def _channels(cls, v):
        missing = [USE_STATES[s] for s in USE_STATES if s not in v]
        if missing or set(v) - set(USE_STATES):
            raise ValueError("渠道对应要按四种使用状态各写一条（未开封 / 开封未使用 / 已使用 / 已翻新）" + (f"，缺：{'、'.join(missing)}" if missing else ""))
        wrong = [USE_STATES[s] for s, c in v.items() if s != "sealed" and c.channel == "new"]
        if wrong:
            raise ValueError(f"只有未开封的才能走新品渠道：{'、'.join(wrong)} 不能对应 new（UWG 风险）")
        return v

    @field_validator("approval_required")
    @classmethod
    def _approval(cls, v):
        unknown = [d for d in v if d not in DISPOSITIONS]
        if unknown:
            raise ValueError(f"不认识的处置 {', '.join(unknown)}")
        return list(dict.fromkeys([*ALWAYS_APPROVAL, *v]))  # destroy / parts_harvest always need the client's approval

    @field_validator("required_photos")
    @classmethod
    def _photos(cls, v):
        kinds = _photo_kinds()

        def check(key: str, items: Any) -> list[str]:
            if not isinstance(items, list) or any(not isinstance(k, str) for k in items):
                raise ValueError(f"必拍照片 {key} 要写成照片类型的列表")
            unknown = [k for k in items if k not in kinds]
            if unknown:
                raise ValueError(f"必拍照片 {key}：不认识的照片类型 {', '.join(unknown)}")
            return list(dict.fromkeys(items))

        out: dict[str, Any] = {}
        for key, items in v.items():
            if key in PHOTO_STEPS:
                out[key] = check(key, items)
            elif key == "process":
                if not isinstance(items, dict) or set(items) - set(PROCESS_ACTIONS):
                    raise ValueError("必拍照片 process 只能写 relabel / repack / clean")
                out[key] = {a: check(f"process.{a}", k) for a, k in items.items()}
            elif key == "release":
                if not isinstance(items, dict) or set(items) - set(DISPOSITIONS):
                    raise ValueError("必拍照片 release 只能按处置写")
                out[key] = {d: check(f"release.{d}", k) for d, k in items.items()}
            else:
                raise ValueError(f"必拍照片里不认识的步骤 {key}")
        return out


def validate_content(raw: Any) -> dict:
    """Validate a standard; a top-level key left out keeps our default (an explicit empty value stays empty)."""
    if isinstance(raw, dict):
        raw = {**copy.deepcopy(DEFAULT_CONTENT), **raw}
    try:
        parsed = StandardContent.model_validate(raw)
    except Exception as exc:  # noqa: BLE001 - pydantic error → one Chinese line per problem
        errors = getattr(exc, "errors", None)
        if callable(errors):
            lines = []
            for e in errors():
                msg = str(e.get("msg") or "")
                msg = msg[len("Value error, "):] if msg.startswith("Value error, ") else msg
                where = ".".join(str(x) for x in e.get("loc") or ())
                lines.append(f"{where}：{msg}" if where else msg)
            bad(422, "等级标准有问题：" + "；".join(lines[:8]))
        bad(422, f"等级标准有问题：{exc}")
    return parsed.model_dump()


# ── access ───────────────────────────────────────────────────────────────────

def content(row: Optional[GradeStandard]) -> dict:
    """The standard's content with any key a stored version lacks filled from the default template."""
    try:
        data = json.loads(row.content_json or "{}") if row is not None else {}
    except ValueError:
        data = {}
    out = copy.deepcopy(DEFAULT_CONTENT)
    if isinstance(data, dict):
        out.update({k: v for k, v in data.items() if k in DEFAULT_CONTENT})
    return out


def grade_def(cont: dict, code: str) -> Optional[dict]:
    return next((g for g in cont.get("grades") or [] if g.get("code") == code), None)


def required(cont: dict, step: str, sub: str = "") -> list[str]:
    photos = cont.get("required_photos") or {}
    if step in ("process", "release"):
        return list((photos.get(step) or {}).get(sub) or [])
    return list(photos.get(step) or [])


def needs_approval(cont: dict, disposition: str) -> bool:
    return disposition in ALWAYS_APPROVAL or disposition in (cont.get("approval_required") or [])


def channel_for(cont: dict, use_state: str) -> dict:
    return (cont.get("channels") or {}).get(use_state) or {"channel": "", "label": ""}


def needs_function_test(cont: dict, *, use_state: str, category: str, value_minor: int, reason: str) -> tuple[bool, str]:
    """(required, why) of the R05a function test by the standard's test rule (default: electronics tested, sealed not)."""
    rule = cont.get("test_rule") or {}
    if rule.get("skip_sealed", True) and use_state == "sealed":
        return False, "未开封的不测"
    if category and category in (rule.get("categories") or []):
        return True, f"品类「{CATEGORIES.get(category, category)}」按标准要测"
    threshold = int(rule.get("value_threshold_minor") or 0)
    if threshold and int(value_minor or 0) >= threshold:
        return True, f"货值达到 {threshold / 100:.2f} € 要测"
    if reason and reason in (rule.get("reasons") or []):
        return True, f"退货原因「{RETURN_REASONS.get(reason, reason)}」要测"
    return False, "按标准不用测"


def video_required(cont: dict, *, use_state: str, value_minor: int) -> bool:
    threshold = int(cont.get("video_value_threshold_minor") or 0)
    return bool(threshold) and use_state != "sealed" and int(value_minor or 0) >= threshold


def ensure_default(db: Session, tenant_id: str) -> None:
    """Seed the default standard once per warehouse (client '' / package '' / version 1). Call before other changes in
    the request: a concurrent seed is caught by the unique key and rolled back."""
    if db.scalar(select(GradeStandard.id).where(GradeStandard.tenant_id == tenant_id, GradeStandard.client_code == "",
                                                GradeStandard.work_package_code == "").limit(1)):
        return
    db.add(GradeStandard(tenant_id=tenant_id, client_code="", work_package_code="", version=1, name=DEFAULT_NAME, current=True,
                         content_json=json.dumps(DEFAULT_CONTENT, ensure_ascii=False), change_note="系统预置（建议值，客户可改）",
                         created_by="system"))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()


def resolve(db: Session, tenant_id: str, client_code: str = "", work_package_code: str = "") -> GradeStandard:
    """The current standard that applies: client + package > client > package > default."""
    ensure_default(db, tenant_id)
    cc, wp = (client_code or "").strip(), (work_package_code or "").strip().upper()
    rows = db.scalars(select(GradeStandard).where(GradeStandard.tenant_id == tenant_id, GradeStandard.current.is_(True),
                                                  GradeStandard.client_code.in_([cc, ""]),
                                                  GradeStandard.work_package_code.in_([wp, ""]))).all()
    best = max(rows, key=lambda r: ((2 if r.client_code and r.client_code == cc else 0) + (1 if r.work_package_code and r.work_package_code == wp else 0),
                                    r.version))
    return best


def standard_dict(row: GradeStandard, *, with_content: bool = True) -> dict:
    d = as_dict(row)
    d.pop("content_json", None)
    scope = ("客户 " + row.client_code if row.client_code else "所有客户") + " · " + ("工作包 " + row.work_package_code if row.work_package_code else "所有工作包")
    d["scope_label"] = scope
    if with_content:
        d["content"] = content(row)
    return d


# ── API ──────────────────────────────────────────────────────────────────────

@router.get("/grade-standards/meta")
def meta(user: User = Depends(current_user)):
    """Labels for every code the return-unit screens use (dropdowns)."""
    from ext.photos import LABELS, RETURN_KINDS, RETURN_VIDEO_KINDS
    return {"dispositions": DISPOSITIONS, "sellable_dispositions": list(SELLABLE_DISPOSITIONS),
            "leaving_dispositions": list(LEAVING_DISPOSITIONS), "always_approval": list(ALWAYS_APPROVAL),
            "use_states": USE_STATES, "lock_states": LOCK_STATES, "function_results": FUNCTION_RESULTS,
            "battery_states": BATTERY_STATES, "data_states": DATA_STATES, "categories": CATEGORIES, "return_reasons": RETURN_REASONS,
            "process_actions": PROCESS_ACTIONS, "photo_kinds": {k: LABELS[k] for k in RETURN_KINDS},
            "video_kinds": {k: LABELS[k] for k in RETURN_VIDEO_KINDS}, "photo_steps": list(PHOTO_STEPS) + ["process", "release"]}


@router.get("/grade-standards")
def list_standards(include_history: bool = False, user: User = Depends(current_user), db: Session = Depends(db_session)):
    ensure_default(db, user.tenant_id)
    db.commit()
    stmt = select(GradeStandard).where(GradeStandard.tenant_id == user.tenant_id)
    if not include_history:
        stmt = stmt.where(GradeStandard.current.is_(True))
    if user.role == "client":
        stmt = stmt.where(GradeStandard.client_code.in_([user.client_code, ""]))
    rows = db.scalars(stmt.order_by(GradeStandard.client_code, GradeStandard.work_package_code, GradeStandard.version.desc())).all()
    return [standard_dict(r) for r in rows]


@router.get("/grade-standards/resolve")
def resolve_view(client_code: str = "", work_package_code: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    if user.role == "client":
        client_code = user.client_code
    row = resolve(db, user.tenant_id, client_code, work_package_code)
    db.commit()
    return standard_dict(row)


def _standard(db: Session, user: User, standard_id: str) -> GradeStandard:
    row = db.scalar(select(GradeStandard).where(GradeStandard.id == standard_id, GradeStandard.tenant_id == user.tenant_id))
    if row is None or (user.role == "client" and row.client_code not in ("", user.client_code)):
        bad(404, "等级标准不存在")
    return row


@router.get("/grade-standards/{standard_id}")
def get_standard(standard_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    return standard_dict(_standard(db, user, standard_id))


class StandardIn(BaseModel):
    client_code: str = Field(default="", max_length=100)
    work_package_code: str = Field(default="", max_length=80)
    name: str = Field(min_length=2, max_length=160)
    content: dict
    change_note: str = Field(default="", max_length=500)


class StandardEditIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    content: dict
    change_note: str = Field(min_length=2, max_length=500)


@router.post("/grade-standards", status_code=201)
def create_standard(body: StandardIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """A standard for a new scope (client and / or work package); an existing scope is changed with PUT (new version)."""
    ensure_default(db, user.tenant_id)
    cc, wp = body.client_code.strip(), body.work_package_code.strip().upper()
    if not cc and not wp:
        bad(409, "默认标准已经有了：要改默认标准请用「修改」（会生成新版本）")
    if db.scalar(select(GradeStandard.id).where(GradeStandard.tenant_id == user.tenant_id, GradeStandard.client_code == cc,
                                                GradeStandard.work_package_code == wp).limit(1)):
        bad(409, "这个客户 / 工作包已经有等级标准：请在原标准上「修改」（会生成新版本，旧版本保留）")
    row = GradeStandard(tenant_id=user.tenant_id, client_code=cc, work_package_code=wp, version=1, name=body.name.strip(),
                        current=True, content_json=json.dumps(validate_content(body.content), ensure_ascii=False),
                        change_note=body.change_note.strip() or "新建", created_by=user.id)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        bad(409, "同时有人在建这个标准：刷新后再试")
    return standard_dict(row)


@router.put("/grade-standards/{standard_id}")
def edit_standard(standard_id: str, body: StandardEditIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Editing never overwrites: the current version is kept (current = False) and version + 1 becomes current. Units
    already registered keep the version they were pinned to."""
    old = db.scalar(select(GradeStandard).where(GradeStandard.id == standard_id, GradeStandard.tenant_id == user.tenant_id)
                    .with_for_update())
    if old is None:
        bad(404, "等级标准不存在")
    if not old.current:
        bad(409, f"这是旧版本（第 {old.version} 版）：请在当前版本上修改")
    new_content = validate_content(body.content)
    if new_content == content(old) and body.name.strip() == old.name:
        bad(409, "内容没有变化，不用发新版本")
    old.current, old.superseded_at = False, utcnow()
    db.flush()
    row = GradeStandard(tenant_id=user.tenant_id, client_code=old.client_code, work_package_code=old.work_package_code,
                        version=old.version + 1, name=body.name.strip(), current=True,
                        content_json=json.dumps(new_content, ensure_ascii=False), change_note=body.change_note.strip(),
                        created_by=user.id)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        bad(409, "同时有人在改这个标准：刷新后再试")
    return standard_dict(row)
