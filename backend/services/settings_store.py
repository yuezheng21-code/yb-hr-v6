"""
渊博579 HR V7 — 系统设置存储

设置保存在 system_settings 表（key → JSON 值），进程内缓存，保存时刷新。
未保存过的键使用 DEFAULTS。保存后立即作用于：
  · 成本测算 / 结算的 P1 时薪与各项费率
  · ArbZG / Zeitkonto 阈值（compliance.ARBZG / ZEITKONTO）
  · 登录会话时长（新签发的 token）
"""
from __future__ import annotations
import json
import threading
from datetime import datetime
from typing import Any, Optional
from sqlalchemy import select
from sqlalchemy.orm import Session
import backend.config as cfg

DEFAULTS: dict[str, Any] = {
    "p1_hourly_rate": cfg.P1_HOURLY,
    "social_rate": cfg.SOCIAL_RATE,
    "vacation_rate": cfg.VACATION_RATE,
    "sick_rate": cfg.SICK_RATE,
    "mgmt_overhead": cfg.MGMT_OVERHEAD,
    "default_margin": 0.20,
    "arbzg_daily_limit": 10.0,
    "arbzg_weekly_limit": 48.0,
    "zeitkonto_max_positive": 120.0,
    "zeitkonto_max_negative": -40.0,
    "payroll_carryover_months": 3,          # 迟到的工时最多往回补几个月；更早的未结算工时只提示，人工核对
    # 集团内部结算：成本加成率；增值税处理 domestic_standard（各公司独立纳税）或 no_vat（已成立增值税税务集团 Organschaft）
    "intercompany_markup": 0.05,
    "intercompany_tax_treatment": "domestic_standard",
    # 智能助手（每个流程页的「问助手」）：关掉后只给规则回答，不调用 AI；密钥在 系统设置 › 智能体模型（AI） 里加密保存（或运行环境变量）
    "assistant_enabled": True,
    # SLA 月报：每月 2 日提醒运营「上月 SLA 月报已可生成」（只提醒，从不自动发给甲方）
    "sla_report_auto": True,
    # 集团结构：sisters = 三家独立 GmbH、同一批股东、没有集团主体（现状）；holding = 已设控股公司持有三家股权
    "group_structure": "sisters",
    # 品牌名（例如「神益实业」）：只用于内部显示和信头上的 "Ein Unternehmen der … Gruppe"，不是法律名称
    "group_brand": "",
    # 下发给客户仓 WMS 的人员名单和单点登录带的显示名：short = 名 + 姓的首字母（如「Ahmed K.」）；emp_no = 只带工号
    # （docs/HR与WMS仓库打通方案.md 1.4 第 5 条；services/wms_downlink.roster_name_policy 每次从数据库读）
    "wms_roster_name_policy": "short",
    # 组织层级的片区（services/org.py）：仓库、区域经理的绑定片区和片区任命都只能用这里的名称
    "regions": ["鲁尔东", "鲁尔西", "南部"],
    # 给客户仓 WMS 下发人员名单（docs/HR与WMS仓库打通方案.md 4.1 / 6.6 / 6.7）：默认关。关着时下发快照里没有 roster，WMS 按阶段 1
    # 的做法（单点登录时建号）。只能用 PUT /api/v1/wms/roster-sync 打开，而且要确认处理活动记录已更新、员工已告知（GUARDED_KEYS）
    "wms_roster_enabled": False,
    # 法定最低培训津贴（Mindestausbildungsvergütung，§ 17 Abs. 2 BBiG）：按「入学年份」→ 第 1 / 2 / 3 / 4 培训年 € / 月（税前）。
    # 第 2–4 年 = 第 1 年 +18 % / +35 % / +40 %。BIBB 每年秋天公布下一年的数字：管理员在「学徒 / Ausbildung」页补上新的一年。
    "mav_table": {"2024": [649, 766, 876, 909], "2025": [682, 805, 921, 955], "2026": [724, 854, 977, 1014],
                  "2027": [764, 902, 1031, 1070]},
    # 全日制培训的每周小时数（含职业学校）：合同周时数低于它 = Teilzeitausbildung（§ 7a BBiG），
    # 法定最低津贴按比例折算（§ 17 Abs. 5 BBiG）。可填 38.5 等小数。
    "ausbildung_fulltime_hours": 40.0,
    "session_timeout_minutes": cfg.ACCESS_TOKEN_EXPIRE_MINUTES,
    "company_name": "渊博579 GmbH",
    "company_address": "",
    "company_representative": "",
    "company_timezone": "Europe/Berlin",
    # 官网（公开页面）联系方式
    "company_email": "",
    "company_phone": "",
    # 财务 / 开票（§ 14 UStG 发票必备信息）
    "company_tax_number": "",       # Steuernummer
    "company_vat_id": "",           # USt-IdNr.
    "company_register": "",         # Handelsregister, z. B. "Amtsgericht Dortmund HRB 12345"
    "company_bank": "",
    "company_iban": "",
    "company_bic": "",
    "vat_rate": 0.19,
    "minimum_wage_scopes": "",
    "holiday_state": "NW",
    # Approvals: entering person ≠ approver, warehouse ≠ finance approver, nobody approves own hours.
    "timesheet_four_eyes": True,
    # Booking coordinates are removed after this many days (0 = keep); distance to the site is kept.
    "clock_location_retention_days": 90,
    # Draft timesheets from complete clock-in/out days. 1.7: the break is what was clocked plus what the worker declared
    # at the clock-out ("declared"; the old "statutory" auto top-up is gone and a stored "statutory" acts as "declared");
    # "recorded" books only the clocked breaks. A break short of § 4 ArbZG is an ArbZG finding, hours are never cut.
    "clock_auto_timesheets": True,
    # 岗前准备 (services/prestart, owner 2026-11-18): an own site worker's first clock-in waits until the onboarding
    # papers, trainings and PPE are done in the system. Off only in an emergency (then the 岗前准备 list still shows it).
    "prestart_gate": True,
    # 法定手续 (services/prestart.STATUTORY_CODES, owner 2026-12-27): the first clock-in of every own newcomer waits until the
    # Sofortmeldung and the written ID notice are recorded. A switch of its own, off only in an emergency.
    "entry_steps_gate": True,
    # 到点必须下班 (services/shift_limits, owner 2026-11-18): nobody is dispatched or starts a job once the day's 10 h are
    # reached, or before the 11 h rest is over. Off only in an emergency (§ 14 ArbZG); the reminders and findings stay.
    "shift_limit_gate": True,
    "auto_break_policy": "declared",
    "planned_break_minutes": 30,   # 1.7: 「Pause genommen: 30 min?」 — the break the clock-out asks about
    "invoice_payment_days": 14,
    # DATEV Buchungsstapel（EXTF）— 科目按税务师的 Kontenrahmen 配置
    "datev_berater_nr": "",
    "datev_mandant_nr": "",
    "datev_skr": "03",
    "datev_fiscal_year_start": 1,    # 财年开始月份
    "datev_account_length": 4,        # Sachkontenlänge from the DATEV mandate
    "datev_revenue_account": "8400",       # 19% 营业收入（SKR03 8400 / SKR04 4400）
    "datev_revenue_rc_account": "8337",    # § 13b 反向征收收入（SKR03 8337 / SKR04 4337）
    # Revenue accounts per invoice tax treatment; empty = not configured → EXTF export refuses those invoices.
    "datev_revenue_reduced_account": "8300",   # 7% 营业收入（SKR03 8300 / SKR04 4300）
    "datev_revenue_ic_account": "",            # 欧盟内免税交付（e.g. SKR03 8125 / SKR04 4125）
    "datev_revenue_export_account": "",        # 出口免税交付（e.g. SKR03 8120 / SKR04 4120）
    "datev_revenue_exempt_account": "",        # 其他免税收入（§ 4 UStG，请按税务师确认）
    "datev_revenue_no_vat_account": "",        # 不征税收入（nicht steuerbar，请按税务师确认）
    "datev_expense_account": "4780",       # 外包人工/劳务费用（SKR03 4780 / SKR04 6780）
    "datev_expense_bu": "9",               # 进项税 19% BU-Schlüssel
    "datev_debitor_start": 10000,
    "datev_kreditor_start": 70000,
    # Separate voucher mappings stay empty until the company accountant supplies them.
    "datev_finance_mappings": [],
    # 现金账科目：{类别: 科目号}，由税务师给出（例 SKR03：advance 1340, bank_deposit/bank_withdrawal 1360,
    # wage_cash 1755, difference 2150/2450）。现金箱自己的科目（SKR03 1000 / SKR04 1600）在现金箱上设置。
    "datev_cash_accounts": {},
    # DATEV LODAS 工资录入（Lohnarten 须与税务师的 Mandant 设置一致）
    "lodas_la_hours": "",
    "lodas_la_piece": "",
    "lodas_la_bonus": "",
    "lodas_la_deduction": "",
    # § 3b EStG: shift bonus parts — steuer- und SV-frei (Grundlohn ≤ 25 €) / steuerfrei, SV-pflichtig (25–50 €).
    # Empty = exported with the taxable bonus (safe default until the Steuerbüro sets up the wage types).
    "lodas_la_sfn_free": "",
    "lodas_la_sfn_sv": "",
}

# (min, max) for numeric keys; strings must be non-empty
_RANGES: dict[str, tuple[float, float]] = {
    "p1_hourly_rate": (0.01, 1000),
    "social_rate": (0, 1), "vacation_rate": (0, 1), "sick_rate": (0, 1),
    "mgmt_overhead": (0, 1), "default_margin": (0, 0.95),
    "arbzg_daily_limit": (1, 24), "arbzg_weekly_limit": (1, 168),
    "zeitkonto_max_positive": (0, 1000), "zeitkonto_max_negative": (-1000, 0),
    "payroll_carryover_months": (1, 12), "intercompany_markup": (0, 0.5),
    "session_timeout_minutes": (5, 7 * 24 * 60),
    "clock_location_retention_days": (0, 3650),
    "vat_rate": (0, 0.5), "invoice_payment_days": (0, 365), "datev_fiscal_year_start": (1, 12),
    "datev_account_length": (4, 8),
    "ausbildung_fulltime_hours": (20, 48),
    "datev_debitor_start": (1, 99999999), "datev_kreditor_start": (1, 99999999),
}

PRICE_MATRIX_KEY = "price_matrix"  # quotation price matrix override (JSON), see quotation_builder

_REQUIRED_TEXT = {"company_name", "company_timezone", "holiday_state"}
# Keys the generic 系统设置 save (PUT /api/v1/admin/system-config) must not change: each has its own audited endpoint
# with preconditions; that endpoint saves with allow_guarded=True.
GUARDED_KEYS: dict[str, str] = {
    "wms_roster_enabled": "wms_roster_enabled 不能在这里改：请在「客户仓 WMS：人员名单」里打开或关闭"
                          "（打开前要确认处理活动记录已更新、员工已告知）",
}
_BUNDESLAENDER = {"BW", "BY", "BE", "BB", "HB", "HH", "HE", "MV", "NI", "NW", "RP", "SL", "SN", "ST", "SH", "TH"}

_lock = threading.Lock()
_cache: dict[str, Any] = dict(DEFAULTS)
_meta: dict[str, Any] = {"updated_at": None, "updated_by": None}
_loaded = False


def _apply_side_effects() -> None:
    from backend.services.compliance import ARBZG, ZEITKONTO
    ARBZG["daily_hard_limit"] = float(_cache["arbzg_daily_limit"])
    ARBZG["weekly_limit"] = float(_cache["arbzg_weekly_limit"])
    ZEITKONTO["max_positive_balance"] = float(_cache["zeitkonto_max_positive"])
    ZEITKONTO["max_negative_balance"] = float(_cache["zeitkonto_max_negative"])
    cfg.ACCESS_TOKEN_EXPIRE_MINUTES = int(_cache["session_timeout_minutes"])


def load(db: Session) -> dict[str, Any]:
    """(Re)load all settings from the database into the cache."""
    global _loaded
    from backend.models.system_setting import SystemSetting
    values = dict(DEFAULTS)
    latest = None
    for row in db.scalars(select(SystemSetting)).all():
        if row.key == PRICE_MATRIX_KEY:
            _restore_price_matrix(row.value)
            continue
        if row.key not in DEFAULTS:
            continue
        try:
            values[row.key] = json.loads(row.value)
        except (ValueError, TypeError):
            continue
        if latest is None or (row.updated_at and row.updated_at > latest.updated_at):
            latest = row
    with _lock:
        _cache.clear()
        _cache.update(values)
        _meta["updated_at"] = latest.updated_at.isoformat() if latest and latest.updated_at else None
        _meta["updated_by"] = latest.updated_by if latest else None
        _loaded = True
        _apply_side_effects()
    return dict(values)


def _restore_price_matrix(raw: str) -> None:
    from backend.services import quotation_builder
    try:
        quotation_builder.update_price_matrix(json.loads(raw))
    except (ValueError, TypeError):
        pass


def save_price_matrix(db: Session, matrix: dict, username: str) -> None:
    """Persist the quotation price matrix override. Caller commits."""
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, PRICE_MATRIX_KEY)
    value = json.dumps(matrix, ensure_ascii=False)
    if row is None:
        db.add(SystemSetting(key=PRICE_MATRIX_KEY, value=value, updated_by=username, updated_at=datetime.utcnow()))
    else:
        row.value, row.updated_by, row.updated_at = value, username, datetime.utcnow()


def _ensure_loaded() -> None:
    if _loaded:
        return
    try:
        from backend.database import SessionLocal
        with SessionLocal() as db:
            load(db)
    except Exception:
        pass  # DB not ready yet — defaults stay in effect


def get(key: str) -> Any:
    _ensure_loaded()
    with _lock:
        return _cache.get(key, DEFAULTS.get(key))


def get_all() -> dict[str, Any]:
    _ensure_loaded()
    with _lock:
        return dict(_cache)


def meta() -> dict[str, Any]:
    with _lock:
        return dict(_meta)


def validate(updates: dict[str, Any], allow_guarded: bool = False) -> dict[str, Any]:
    """Return cleaned updates; raise ValueError with a readable message. A GUARDED_KEYS key is refused unless the
    caller is that key's own endpoint (allow_guarded)."""
    clean: dict[str, Any] = {}
    for k, v in updates.items():
        if k not in DEFAULTS:
            continue
        if k in GUARDED_KEYS and not allow_guarded:
            raise ValueError(GUARDED_KEYS[k])
        default = DEFAULTS[k]
        if k == "datev_finance_mappings":
            from backend.services.finance_exports import validate_datev_finance_mappings
            clean[k] = validate_datev_finance_mappings(v)
            continue
        if k == "datev_cash_accounts":
            from backend.services.cash import validate_cash_accounts
            clean[k] = validate_cash_accounts(v)
            continue
        if k == "regions":
            from backend.services.org import validate_regions
            clean[k] = validate_regions(v)
            continue
        if k == "mav_table":
            from backend.services.ausbildung import validate_mav_table
            clean[k] = validate_mav_table(v)
            continue
        if isinstance(default, bool):
            if not isinstance(v, bool):
                raise ValueError(f"{k} 必须是 true/false")
            clean[k] = v
            continue
        if isinstance(default, str):
            if not isinstance(v, str) or (not v.strip() and k in _REQUIRED_TEXT):
                raise ValueError(f"{k} 不能为空")
            if k == "intercompany_tax_treatment" and v.strip() not in {"domestic_standard", "no_vat"}:
                raise ValueError("intercompany_tax_treatment 须为 domestic_standard 或 no_vat")
            if k == "auto_break_policy" and v.strip() not in {"declared", "recorded", "statutory"}:
                raise ValueError("auto_break_policy 须为 declared（按申报）或 recorded（只按打卡记录）")
            if k == "group_structure" and v.strip() not in {"sisters", "holding"}:
                raise ValueError("group_structure 须为 sisters（姐妹公司，无集团主体）或 holding（控股）")
            if k == "wms_roster_name_policy" and v.strip() not in {"short", "emp_no"}:
                raise ValueError("wms_roster_name_policy 须为 short（名 + 姓的首字母）或 emp_no（只带工号）")
            if k == "holiday_state" and v.strip().upper() not in _BUNDESLAENDER:
                raise ValueError("holiday_state 须为联邦州代码，如 NW、BY、HE")
            clean[k] = v.strip().upper() if k in {"holiday_state", "minimum_wage_scopes"} else v.strip()
            continue
        try:
            num = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} 必须是数字")
        lo, hi = _RANGES.get(k, (float("-inf"), float("inf")))
        if not lo <= num <= hi:
            raise ValueError(f"{k} 超出范围 [{lo}, {hi}]")
        clean[k] = int(num) if isinstance(default, int) and not isinstance(default, bool) else num
    return clean


def save(db: Session, updates: dict[str, Any], username: str, allow_guarded: bool = False) -> dict[str, Any]:
    """Validate, persist and refresh cache. Returns {key: (old, new)} for changed keys. Caller commits.
    allow_guarded: only for the own endpoint of a GUARDED_KEYS key."""
    from backend.models.system_setting import SystemSetting
    clean = validate(updates, allow_guarded)
    current = get_all()
    changed = {k: (current.get(k), v) for k, v in clean.items() if current.get(k) != v}
    now = datetime.utcnow()
    for k, (_, v) in changed.items():
        row = db.get(SystemSetting, k)
        if row is None:
            db.add(SystemSetting(key=k, value=json.dumps(v, ensure_ascii=False), updated_by=username, updated_at=now))
        else:
            row.value = json.dumps(v, ensure_ascii=False)
            row.updated_by = username
            row.updated_at = now
    return changed
