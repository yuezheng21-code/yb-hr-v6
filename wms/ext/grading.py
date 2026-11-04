"""等级标准 (grading standards) for returned units: docs/逆向处理与售后维修专项方案.md 2.3, 3.1, 3.2 (W2).

A standard is kept per tenant and scope: client_code '' = any client, work_package_code '' = any work package; the most
specific current version applies (client + package > client > package > default). A standard is never changed in place:
saving an edit adds version + 1 and keeps the old row (current = False), so every unit keeps the version it was handled
with (ReturnUnit.grade_standard_id / grade_standard_version are pinned when the unit is registered).

What a standard holds (content_json, DEFAULT_CONTENT is the template we seed for every warehouse; customers override it
per client / work package — owner decision 2026-11: we set sensible defaults, the customer may replace them):
  grades            [{code, name, appearance, function, packaging, default_disposition, allowed_dispositions, sellable,
                      function_ok_required}] — A–D from 3.1. A is 「A 完好可售」, never 「全新」 / 新品 / Neuware / New (an
                      opened return sold as new is a UWG risk); C and D are never sellable and can never be restocked.
  channels          use state → {channel, label, sellable_disposition}: the sales channel follows the use state, not the
                      letter (sealed → new, opened_unused → open box / B-Ware without a warranty cut, used → used grades,
                      refurbished → refurbished). Only 'sealed' may map to the 'new' channel, and only a sealed unit goes
                      back into the original SKU's sellable stock (restock / repack_relabel). A sellable grade of any other
                      use state goes to sellable_disposition (default b_stock: booked on hold under the channel, never
                      picked by normal outbound allocation).
  required_photos   photo kinds per step, enforced server-side (ext/return_units.py)
  approval_required dispositions that wait for the client's approver; destroy and parts_harvest always do
  test_rule         when the R05a function test is required: category / value / return reason; sealed units are not tested
  video_value_threshold_minor   opened units at or above this value need an unboxing video (0 = never)
  storage_categories  categories that hold data: inspection must judge the storage (no_storage / pending_wipe) and a
                      unit only leaves for resale or a third party with no_storage / wiped / media_destroyed (an IMEI
                      always counts as a storage device)
  lockable_categories categories with activation lock / FRP / MDM: lock 'unknown' blocks sale and third parties;
                      lock_check_skip_sealed lets sealed units skip the lock check (default yes)
                      An EMPTY category (not chosen yet) counts as a storage and lockable device that needs the
                      function test (fail-safe): only an explicit category outside these lists skips the data judgement /
                      lock check / test. The category is required at inspection (ext/return_units.inspect_unit, 422
                      「先选品类」).
  client_label_photos label photos (outer_box / shipping_label: the end customer's name and address) are shown to the
                      client's accounts only when that client's own standard sets this (default false; ext/photos.py)
Repair depth is module swap only (owner decision 2026-11): the 'repair' disposition only queues the unit for a module-swap
repair; no component-level repair and no electronic fault diagnosis (R05b)."""
from __future__ import annotations

import copy
import json
import re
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
NEW_GOODS_DISPOSITIONS = ("restock", "repack_relabel")                    # back into the original SKU's sellable stock: sealed only
LOCK_CHECK_DISPOSITIONS = ("restock", "repack_relabel", "b_stock", "liquidation", "donation")  # sold or given to a third party
LEAVING_DISPOSITIONS = ("rtv", "return_to_client", "liquidation", "donation", "recycle", "destroy", "parts_harvest")
ALWAYS_APPROVAL = ("destroy", "parts_harvest")                           # never without the client's approver
NEVER_SELLABLE_GRADES = ("C", "D")
USE_STATES = {"sealed": "未开封", "opened_unused": "开封未使用", "used": "已使用", "refurbished": "已翻新"}
USE_STATE_SHORT = {"sealed": "未开封", "opened_unused": "开封品", "used": "二手", "refurbished": "翻新"}
LOCK_STATES = {"none": "无锁", "activation_lock": "激活锁（iCloud）", "frp": "Google FRP", "mdm": "MDM 管理锁",
               "blacklist": "黑名单", "unknown": "未查"}
LOCKED = ("activation_lock", "frp", "mdm", "blacklist")
FUNCTION_RESULTS = {"untested": "未测", "pass": "通过", "ntf": "NTF（未发现故障）", "fail": "不通过"}
BATTERY_STATES = {"none": "没有电池", "ok": "电池正常", "damaged": "电池损坏", "swollen": "电池鼓包"}
BATTERY_STOP = ("damaged", "swollen")
DATA_STATES = {"no_storage": "没有存储", "pending_wipe": "待擦除", "wiped": "已擦除（有证书）", "media_destroyed": "存储已销毁",
               "sealed_no_data": "未开封（没开过机，没有个人数据）"}
DATA_CLEARED = ("no_storage", "wiped", "media_destroyed", "sealed_no_data")  # sealed_no_data only while the unit is sealed
CATEGORIES = {"phone": "手机", "computer": "电脑", "tablet": "平板", "small_appliance": "小家电", "tv_monitor": "电视 / 显示器",
              "power_bank": "移动电源", "audio": "音频设备", "wearable": "穿戴设备", "game_console": "游戏机",
              "electronics": "其他电子产品", "apparel": "服装鞋包", "footwear": "鞋类", "home": "家居", "other": "其他"}
# ESPR (Verordnung (EU) 2024/1781) Art. 25: unsold apparel / footwear (consumer returns included) of large enterprises may not
# be destroyed from 2026-07-19 (medium-sized from 2030-07-19, micro / small exempt); a destroy of such a product needs one of
# these grounds, recorded with the approval.
ESPR_CATEGORIES = ("apparel", "footwear")
ESPR_EXEMPTIONS = {
    "health_safety": "健康、卫生或安全原因（含召回）",
    "damaged_unrepairable": "损坏（搬运中或退回后发现），修复成本不成比例",
    "unfit_for_purpose": "不适合预定用途",
    "donation_refused": "捐赠被拒（有拒绝记录）",
    "unfit_reuse": "不适合再使用、再制造",
    "ip_infringement": "侵犯知识产权（含假货）",
    "least_impact": "销毁是对环境影响最小的方案（有书面评估）",
    "sme_exempt": "客户是小 / 微企业（不受销毁禁令约束）",
    "medium_until_2030": "客户是中型企业（2030-07-19 前不受约束）"}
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
    "channels": {  # only sealed goes back into the original SKU; A / B of the other use states go to B-stock (on hold)
        "sealed": {"channel": "new", "label": "新品（未开封）", "sellable_disposition": ""},
        "opened_unused": {"channel": "open_box", "label": "开封品 / B-Ware（开封未使用，不得缩短保修期）",
                          "sellable_disposition": "b_stock"},
        "used": {"channel": "used", "label": "二手成色（缩短保修期须事先单独、明确告知，§ 476 Abs. 2 BGB）",
                 "sellable_disposition": "b_stock"},
        "refurbished": {"channel": "refurbished", "label": "翻新渠道（按翻新件标注）", "sellable_disposition": "b_stock"}},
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
    "storage_categories": ["phone", "computer", "tablet", "wearable", "game_console", "tv_monitor", "electronics"],
    "lockable_categories": ["phone", "tablet", "computer", "wearable", "game_console"],
    "lock_check_skip_sealed": True,
    "client_label_photos": False,  # only a client's own standard may open label photos to that client (written agreement)
}
DEFAULT_NAME = "默认等级标准（A–D，专项方案 3.1）"


def _photo_kinds() -> set[str]:
    from ext.photos import KINDS, VIDEO_KINDS
    return set(KINDS) | set(VIDEO_KINDS)


# ── content validation ───────────────────────────────────────────────────────

# Words that claim "new" (UWG: an opened / used return is not new goods). Checked case-insensitively; the Latin words only as
# whole words, so "Neuware" / "Brand new" / "OVP-neu" / "brandneu" / "fabrikneu" / "Neuzustand" / "Neue Ware" are caught and
# "renew" / "neutral" / "Neukunde" are not; the German adjectives and nouns also with their endings (brandneue Ware,
# brandneues Gerät, fabrikneue Ware, nagelneuer Zustand, Neugeräte, Neuprodukte, Neuwaren). Chinese: 全新 / 新品 / 新货 /
# 新机 / 崭新 / 准新 / 近新 and the condition grades 99新 / 9.5成新 (any digits before 新) and 九成新 / 九成五新 / 九五新
# (Chinese numerals + 成 + 新, or two or more numerals + 新; a single numeral without 成 is ordinary text: 统一新标签).
# 翻新 (refurbished) is never a "new" claim and is taken out first. Like-new words (wie neu / neuwertig / 如新 / 焕然一新) are allowed only where like_new_ok says so (the used
# channel together with 二手 / gebraucht).
_L = "a-zäöüß"
_CN_NUM = "〇零一二两三四五六七八九十百"
_NEW_CJK = re.compile(rf"全新|新品|新货|新机|崭新|准新|近新|\d+(?:[.,]\d+)?\s*[%％]?\s*成?\s*新|"
                      rf"[{_CN_NUM}]+\s*成\s*[{_CN_NUM}]*\s*新|[{_CN_NUM}]{{2,}}\s*新")
_ENDING = "(?:e|er|es|en|em)?"  # German adjective endings: brandneue / brandneuer / brandneues / brandneuen / brandneuem
_NEW_LATIN = re.compile(rf"(?<![{_L}])(brand[\s_-]*new|(?:brand|fabrik|nagel|funkelnagel|laden)[\s_-]*neu{_ENDING}|ovp[\s_-]*neu|"
                        rf"neuwaren?|neuzustand|neue?[\s_-]*ware|neu(?:ger(?:ä|ae)t|produkt|artikel)(?:e|en|s|n)?|neu{_ENDING}|new)"
                        rf"(?![{_L}])", re.I)
_LIKE_NEW = re.compile(rf"(?<![{_L}])(?:wie[\s_-]*neu|neuwertig[{_L}]*)(?![{_L}])|如新|焕然一新", re.I)
_USED_WORDS = re.compile(r"二手|gebraucht", re.I)
_NEW_CHANNEL_CODE = re.compile(r"^(new|neu|neuware|brand_new)$|^new_")
# Words that claim a sealed / unopened unit (UWG: only the use state 'sealed' may say so; a grade name or the channel of an
# opened / used / refurbished unit saying 原封 / OVP sells an opened return as sealed new goods): 原封 / 未拆封 / 未开封 /
# 未启封 / 未拆箱 / 原厂封口 / 原厂密封, ungeöffnet, originalverpackt, (original)versiegelt, factory sealed / sealed, OVP —
# Latin as whole words, with the German endings. Negated phrases are not claims and are taken out first: 非原封 / 不是原封,
# ohne / keine / nicht (in) OVP, nicht versiegelt, not / no sealed … ("unsealed" / "resealed" are other words).
_SEALED_CJK = re.compile(r"原封|未拆封|未开封|未启封|未拆箱|原厂(?:封口|密封)")
_SEALED_LATIN = re.compile(rf"(?<![{_L}])(unge(?:ö|oe|o)ffnet{_ENDING}|original[\s_-]*(?:verpackt|versiegelt){_ENDING}|versiegelt{_ENDING}|"
                           rf"(?:factory[\s_-]*)?sealed|ovp)(?![{_L}])", re.I)
_NOT_SEALED = re.compile(rf"(?:非|不是|并非)(?:原封|原厂封口)|(?<![{_L}])(?:nicht|ohne|keine?|kein|not|no|without)[\s_-]+(?:in[\s_-]+)?"
                         rf"(?:ovp|originalverpackung|original[\s_-]*verpackt{_ENDING}|(?:original[\s_-]*)?versiegelt{_ENDING}|"
                         rf"(?:factory[\s_-]*)?sealed|unge(?:ö|oe|o)ffnet{_ENDING})(?![{_L}])", re.I)


def new_claim(text: str, *, like_new_ok: bool = False) -> str:
    """The first word in text that claims new goods ('' = none). like_new_ok: 'wie neu' / neuwertig / 如新 / 焕然一新 are
    allowed (only a used channel whose label also says 二手 / gebraucht)."""
    t = (text or "").replace("翻新", "翻")
    hit = _LIKE_NEW.search(t)
    if hit:
        if not like_new_ok:
            return hit.group(0)
        t = _LIKE_NEW.sub(" ", t)
    hit = _NEW_CJK.search(t)
    if hit:
        return hit.group(0)
    hit = _NEW_LATIN.search(t)
    return hit.group(0) if hit else ""


def sealed_claim(text: str) -> str:
    """The first word in text that claims a sealed / unopened unit ('' = none): refused in grade names and in the labels and
    codes of the non-sealed channels (allowed for the sealed channel only)."""
    t = _NOT_SEALED.sub(" ", text or "")
    hit = _SEALED_CJK.search(t) or _SEALED_LATIN.search(t)
    return hit.group(0) if hit else ""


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
        word = new_claim(self.name)
        if word:
            raise ValueError(f"等级 {self.code} 的名称不能写「{word}」：开封、用过的退货不能当新品卖（UWG 风险），未开封的由「使用状态」"
                             "走新品渠道；「如新 / wie neu / neuwertig」只能写在二手渠道的标签里（同时写「二手」）")
        word = sealed_claim(self.name)
        if word:
            raise ValueError(f"等级 {self.code} 的名称不能写「{word}」：是不是原封 / 未开封由「使用状态」记（只有未开封的走新品渠道），"
                             "等级名称写了会把开封的退货当原封新品卖（UWG 风险）")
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
    sellable_disposition: str = Field(default="", max_length=20)  # where a sellable grade goes ('' = the grade's default)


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
    storage_categories: list[str] = Field(default_factory=list, max_length=len(CATEGORIES))
    lockable_categories: list[str] = Field(default_factory=list, max_length=len(CATEGORIES))
    lock_check_skip_sealed: bool = True
    client_label_photos: bool = False  # label photos for the client's accounts: only on a client's own standard (ext/photos.py)

    @field_validator("storage_categories", "lockable_categories")
    @classmethod
    def _categories(cls, v):
        unknown = [c for c in v if c not in CATEGORIES]
        if unknown:
            raise ValueError(f"不认识的品类 {', '.join(unknown)}")
        return list(dict.fromkeys(v))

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
        problems = []
        for s, c in v.items():
            if s == "sealed":
                if c.sellable_disposition and c.sellable_disposition not in SELLABLE_DISPOSITIONS:
                    problems.append(f"未开封的可售处置只能是 {'、'.join(SELLABLE_DISPOSITIONS)}")
                continue
            if _NEW_CHANNEL_CODE.match(c.channel) or new_claim(c.channel, like_new_ok=s == "used" and bool(_USED_WORDS.search(c.channel))):
                problems.append(f"只有未开封的才能走新品渠道：{USE_STATES[s]} 的渠道代码不能是 {c.channel}（UWG 风险）")
            elif sealed_claim(c.channel):
                problems.append(f"只有未开封的渠道能写原封 / 未开封：{USE_STATES[s]} 的渠道代码不能是 {c.channel}（UWG 风险）")
            word = new_claim(c.label, like_new_ok=s == "used" and bool(_USED_WORDS.search(c.label)))
            if word:
                problems.append(f"{USE_STATES[s]} 的渠道名称不能写「{word}」：只有未开封的是新品（UWG 风险）；"
                                "「如新 / wie neu / neuwertig」只能用在二手渠道，并且同时写「二手 / gebraucht」")
            word = sealed_claim(c.label)
            if word:
                problems.append(f"{USE_STATES[s]} 的渠道名称不能写「{word}」：只有未开封的渠道能写原封 / 未开封 / OVP / versiegelt（UWG 风险）")
            if c.sellable_disposition in NEW_GOODS_DISPOSITIONS:
                problems.append(f"{USE_STATES[s]} 的可售件不能回原 SKU 当新品上架：请用 b_stock（B 品，按渠道单独存放）")
            elif c.sellable_disposition and c.sellable_disposition not in DISPOSITIONS:
                problems.append(f"{USE_STATES[s]}：不认识的处置 {c.sellable_disposition}")
        if problems:
            raise ValueError("；".join(problems))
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


def _label_photo_scope(cont: dict, client_code: str) -> None:
    """client_label_photos opens the label photos (end customer's name and address) to one client's accounts, on that
    client's written agreement: only on a standard of that client (on a default / package standard it would open nothing,
    ext/photos.client_may_see_kind reads the client's own standards only)."""
    if cont.get("client_label_photos") and not client_code:
        bad(422, "面单照对客户开放（client_label_photos）只能在某个客户自己的等级标准里打开（要有这个客户的书面约定）；"
                 "默认标准和只按工作包的标准不能打开")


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


def sold_as_new_ok(cont: dict, use_state: str) -> bool:
    """Only a sealed unit whose standard maps sealed to the 'new' channel goes back into the original SKU's sellable stock
    (restock / repack_relabel): anything opened, used or refurbished sold under the new-goods SKU is a UWG risk."""
    return use_state == "sealed" and channel_for(cont, "sealed").get("channel") == "new"


def default_disposition(cont: dict, gdef: dict, use_state: str) -> str:
    """The grade's default disposition for this use state: a sellable grade that defaults to restock / repack_relabel goes
    to the channel's sellable_disposition (default b_stock) when the unit is not sealed."""
    d = gdef.get("default_disposition") or ""
    if d not in NEW_GOODS_DISPOSITIONS or sold_as_new_ok(cont, use_state):
        return d
    allowed = gdef.get("allowed_dispositions") or []
    alt = channel_for(cont, use_state).get("sellable_disposition") or "b_stock"
    for option in (alt, "b_stock", "quarantine"):
        if option in allowed and option not in NEW_GOODS_DISPOSITIONS:
            return option
    return ""


def has_storage(cont: dict, category: str, imei: str = "") -> bool:
    """A unit that can hold personal data: its category is in storage_categories, it has an IMEI (a mobile device), or its
    category is empty (not chosen: fail-safe, it may be a phone). Only an explicit category outside the list skips it."""
    return bool(imei) or not category or category in (cont.get("storage_categories") or [])


def lock_check_needed(cont: dict, category: str, imei: str, use_state: str) -> bool:
    """Lock state 'unknown' blocks sale / third parties for lockable categories (an IMEI counts as one, an empty category
    too: fail-safe); sealed units skip the check when the standard allows it (lock_check_skip_sealed, default yes)."""
    if use_state == "sealed" and cont.get("lock_check_skip_sealed", True):
        return False
    return bool(imei) or not category or category in (cont.get("lockable_categories") or [])


def needs_function_test(cont: dict, *, use_state: str, category: str, value_minor: int, reason: str) -> tuple[bool, str]:
    """(required, why) of the R05a function test by the standard's test rule (default: electronics tested, sealed not). An
    EMPTY category (not chosen: registered without one, or from before the category was required) is tested (fail-safe:
    it may be a phone); only an explicit category outside the rule's list goes on to the value / reason checks."""
    rule = cont.get("test_rule") or {}
    if rule.get("skip_sealed", True) and use_state == "sealed":
        return False, "未开封的不测"
    if not category:
        return True, "品类没选，按要测处理（先选品类）"
    if category in (rule.get("categories") or []):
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
            "new_goods_dispositions": list(NEW_GOODS_DISPOSITIONS), "lock_check_dispositions": list(LOCK_CHECK_DISPOSITIONS),
            "data_cleared_states": list(DATA_CLEARED), "espr_categories": list(ESPR_CATEGORIES), "espr_exemptions": ESPR_EXEMPTIONS,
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
    new_content = validate_content(body.content)
    _label_photo_scope(new_content, cc)
    row = GradeStandard(tenant_id=user.tenant_id, client_code=cc, work_package_code=wp, version=1, name=body.name.strip(),
                        current=True, content_json=json.dumps(new_content, ensure_ascii=False),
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
    _label_photo_scope(new_content, old.client_code)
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
