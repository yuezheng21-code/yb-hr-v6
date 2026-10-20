"""Shared validation and version history for per-warehouse recording and disclosure profiles."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

PROFILE_DEFAULTS: dict[str, dict[str, Any]] = {
    "capture_profile": {
        "recording_mode": "mixed",
        "source_priority": ["client_wms", "warehouse_terminal", "worker", "subcontractor", "manual"],
        "time_rounding_minutes": 1,
        "piece_unit_mapping": {},
        "required_fields": {
            "time": ["work_date", "shift_id", "start_at", "end_at", "break_minutes"],
            "piece": ["work_date", "task_ref", "operation_code", "quantity", "unit"],
        },
        "required_confirmations": ["worker", "client", "employer"],
        "correction_requires_reason": True,
        "subcontractor_scope": "delivery_evidence_only",
    },
    "client_export_profile": {
        "allowed_granularities": ["summary", "operation", "daily_operation"],
        "default_granularity": "daily_operation",
        "visible_fields": ["date", "warehouse", "operation", "unit", "qty", "hours", "uph", "efficiency", "error_qty"],
        "formats": ["xlsx", "pdf", "csv"],
    },
    "settlement_profile": {
        "detail_mode": "summary",
        "visible_fields": ["date", "warehouse", "operation", "unit", "qty", "hours", "client_amount"],
        "formats": ["xlsx", "pdf", "csv"],
    },
}
GRANULARITIES = ("summary", "operation", "daily_operation")
EXPORT_FORMATS = ("xlsx", "pdf", "csv")
CAPTURE_MODES = ("manual", "terminal", "wms", "mixed", "subcontractor")

_OPERATION_FIELDS = {"date", "warehouse", "operation", "unit", "qty", "hours", "uph", "efficiency", "error_qty"}
_SETTLEMENT_FIELDS = {"date", "warehouse", "operation", "unit", "qty", "hours", "client_amount"}


def profile_settings(profile: Any, kind: str) -> dict[str, Any]:
    """Read a versioned profile or an older plain settings object with safe defaults."""
    defaults = deepcopy(PROFILE_DEFAULTS[kind])
    if not isinstance(profile, dict):
        return defaults
    settings = profile.get("settings", profile)
    if not isinstance(settings, dict):
        return defaults
    defaults.update(deepcopy(settings))
    return defaults


def validate_profile(kind: str, settings: Any) -> dict[str, Any]:
    if kind not in PROFILE_DEFAULTS:
        raise ValueError("未知的仓库档案类型")
    value = deepcopy(PROFILE_DEFAULTS[kind])
    if settings is not None:
        if not isinstance(settings, dict):
            raise ValueError("仓库档案必须是 JSON 对象")
        if isinstance(settings.get("settings"), dict):
            settings = settings["settings"]
        value.update(deepcopy(settings))

    if kind == "capture_profile":
        if value["recording_mode"] not in CAPTURE_MODES:
            raise ValueError("recording_mode 必须为 manual、terminal、wms、mixed 或 subcontractor")
        try:
            rounding = int(value["time_rounding_minutes"])
        except (TypeError, ValueError) as exc:
            raise ValueError("time_rounding_minutes 必须是 1–60 的整数") from exc
        if not 1 <= rounding <= 60:
            raise ValueError("time_rounding_minutes 必须是 1–60 的整数")
        value["time_rounding_minutes"] = rounding
        sources = value.get("source_priority")
        if not isinstance(sources, list) or not sources or not all(isinstance(x, str) and x.strip() for x in sources):
            raise ValueError("source_priority 必须是非空来源列表")
        unit_mapping = value.get("piece_unit_mapping")
        if not isinstance(unit_mapping, dict):
            raise ValueError("piece_unit_mapping 必须是作业代码到计量单位的 JSON 对象")
        required_fields = value.get("required_fields")
        if not isinstance(required_fields, dict) or any(
            not isinstance(required_fields.get(key), list)
            or not all(isinstance(item, str) and item.strip() for item in required_fields[key])
            for key in ("time", "piece")
        ):
            raise ValueError("required_fields 必须分别包含 time 与 piece 字段列表")
        confirmation_values = value.get("required_confirmations")
        if not isinstance(confirmation_values, list) or not all(isinstance(x, str) for x in confirmation_values):
            raise ValueError("required_confirmations 必须是角色列表")
        required = set(confirmation_values)
        if not {"worker", "client", "employer"}.issubset(required):
            raise ValueError("工时/计件核验必须保留 worker、client、employer 三方状态")
        if value.get("subcontractor_scope") != "delivery_evidence_only":
            raise ValueError("分包项目的仓库采集范围固定为履约/验收证据；人员和工资由其法律雇主管理")
    elif kind == "client_export_profile":
        allowed = value.get("allowed_granularities")
        if not isinstance(allowed, list) or not allowed or any(x not in GRANULARITIES for x in allowed):
            raise ValueError("allowed_granularities 必须至少包含一种有效粒度")
        if value.get("default_granularity") not in allowed:
            raise ValueError("default_granularity 必须包含在 allowed_granularities 中")
        fields = value.get("visible_fields")
        if not isinstance(fields, list) or "warehouse" not in fields or any(not isinstance(x, str) or x not in _OPERATION_FIELDS for x in fields):
            raise ValueError("visible_fields 必须是允许的甲方核对字段，并包含 warehouse")
        _validate_formats(value.get("formats"))
    elif kind == "settlement_profile":
        if value.get("detail_mode") not in {"summary", "line"}:
            raise ValueError("结算披露 detail_mode 只能是 summary 或 line")
        fields = value.get("visible_fields")
        if not isinstance(fields, list) or "warehouse" not in fields or "client_amount" not in fields or any(not isinstance(x, str) or x not in _SETTLEMENT_FIELDS for x in fields):
            raise ValueError("visible_fields 必须是允许的结算字段，并包含 warehouse 和 client_amount")
        _validate_formats(value.get("formats"))
    return value


def _validate_formats(formats: Any) -> None:
    if not isinstance(formats, list) or not formats or any(not isinstance(x, str) or x not in EXPORT_FORMATS for x in formats):
        raise ValueError("formats 必须至少包含 xlsx、pdf 或 csv 中的一种")
    if not {"xlsx", "pdf"}.intersection(formats):
        raise ValueError("甲方核对与结算必须至少开放 XLSX 或 PDF 下载")


def make_versioned_profile(previous: Any, kind: str, settings: dict[str, Any], updated_by: str) -> dict[str, Any]:
    old_version = int(previous.get("version") or 0) if isinstance(previous, dict) else 0
    history = list(previous.get("history") or []) if isinstance(previous, dict) else []
    if old_version:
        history.append({
            "version": old_version,
            "settings": profile_settings(previous, kind),
            "updated_at": previous.get("updated_at"),
            "updated_by": previous.get("updated_by"),
        })
    return {
        "version": old_version + 1,
        "settings": deepcopy(settings),
        "updated_at": datetime.utcnow().isoformat(timespec="seconds"),
        "updated_by": updated_by,
        "history": history[-25:],
    }
