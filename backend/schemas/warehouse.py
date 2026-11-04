from __future__ import annotations
import re
from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, field_validator

from backend.models.warehouse import WMS_MODES


def _check_wms_mode(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = str(value).strip().lower()
    if value not in WMS_MODES:
        raise ValueError("WMS 模式只能是 none（不用 WMS）、labour（只记作业）、hub（作业中枢）或 stock「自营仓（暂不开放）」")
    return value


class WarehouseBase(BaseModel):
    code: str
    name: str
    # 组织层级 (services/org.py): warehouse = a client site; office = the office tier's clock point (no region, WMS or client)
    site_type: Optional[str] = "warehouse"
    zone: Optional[str] = None
    address: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    clock_radius_m: int = 1000
    manager: Optional[str] = None
    phone: Optional[str] = None
    biz_line: Optional[str] = None
    client_settlement_type: Optional[str] = None
    capture_profile: Optional[dict[str, Any]] = None
    client_export_profile: Optional[dict[str, Any]] = None
    settlement_profile: Optional[dict[str, Any]] = None
    rate_hourly: Optional[float] = None
    rate_load_20gp: Optional[float] = None
    rate_unload_20gp: Optional[float] = None
    rate_load_40gp: Optional[float] = None
    rate_unload_40gp: Optional[float] = None
    rate_45hc: Optional[float] = None
    status: str = "active"
    wms_mode: str = "none"
    notes: Optional[str] = None

    @field_validator("wms_mode")
    @classmethod
    def validate_wms_mode(cls, value: str) -> str:
        return _check_wms_mode(value) or "none"

    @field_validator("latitude")
    @classmethod
    def validate_latitude(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not -90 <= value <= 90:
            raise ValueError("纬度必须在 -90 到 90 之间")
        return value

    @field_validator("longitude")
    @classmethod
    def validate_longitude(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not -180 <= value <= 180:
            raise ValueError("经度必须在 -180 到 180 之间")
        return value

    @field_validator("clock_radius_m")
    @classmethod
    def validate_clock_radius(cls, value: int) -> int:
        if not 50 <= value <= 10_000:
            raise ValueError("打卡半径必须在 50 到 10000 米之间")
        return value


WAREHOUSE_CODE_RE = re.compile(r"[A-Z0-9-]{2,10}")


class WarehouseCreate(WarehouseBase):
    @field_validator("code", mode="before")
    @classmethod
    def validate_code(cls, value: Any) -> str:
        """The code names the warehouse everywhere (lookups, push keys, WMS warehouse code = code lower case): trimmed,
        upper case, 2–10 letters A–Z, digits or '-'. Only on create — existing codes are read back as they are."""
        code = str(value if value is not None else "").strip()
        code = code.upper() if code.isascii() else ""   # 'ß' / 'ı' would upper-case into ASCII letters
        if not WAREHOUSE_CODE_RE.fullmatch(code):
            raise ValueError("仓库代码只能用英文字母、数字和横线（-），2 到 10 位，例如 DO1 或 ESN-2")
        return code


class WarehouseUpdate(BaseModel):
    name: Optional[str] = None
    site_type: Optional[str] = None
    zone: Optional[str] = None
    address: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    clock_radius_m: Optional[int] = None
    manager: Optional[str] = None
    phone: Optional[str] = None
    biz_line: Optional[str] = None
    client_settlement_type: Optional[str] = None
    capture_profile: Optional[dict[str, Any]] = None
    client_export_profile: Optional[dict[str, Any]] = None
    settlement_profile: Optional[dict[str, Any]] = None
    rate_hourly: Optional[float] = None
    rate_load_20gp: Optional[float] = None
    rate_unload_20gp: Optional[float] = None
    rate_load_40gp: Optional[float] = None
    rate_unload_40gp: Optional[float] = None
    rate_45hc: Optional[float] = None
    status: Optional[str] = None
    wms_mode: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("wms_mode")
    @classmethod
    def validate_wms_mode(cls, value: Optional[str]) -> Optional[str]:
        return _check_wms_mode(value)

    @field_validator("latitude")
    @classmethod
    def validate_latitude(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not -90 <= value <= 90:
            raise ValueError("纬度必须在 -90 到 90 之间")
        return value

    @field_validator("longitude")
    @classmethod
    def validate_longitude(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not -180 <= value <= 180:
            raise ValueError("经度必须在 -180 到 180 之间")
        return value

    @field_validator("clock_radius_m")
    @classmethod
    def validate_clock_radius(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and not 50 <= value <= 10_000:
            raise ValueError("打卡半径必须在 50 到 10000 米之间")
        return value


class WarehouseOut(WarehouseBase):
    id: int
    created_at: datetime
    # read-only, derived (routers/warehouses._derived): never written through this schema
    wms_mode_label: Optional[str] = None
    linked_customers: Optional[list[dict[str, Any]]] = None      # CustomerWarehouseLink → [{id, name}]
    active_work_packages: Optional[int] = None
    people_today: Optional[dict[str, int]] = None                # employee_site_codes today: total / home / placed_only
    wms: Optional[dict[str, Any]] = None                         # the WMS instance(s) of this warehouse, no secrets
    # the six rate_* fields and client_settlement_type are legacy client prices (P0-7: fallback with a warning only
    # when a work package has no price; to be moved to contract prices). Unchanged this round, only marked.
    legacy_rates: bool = True
    legacy_rates_hint: Optional[str] = None

    model_config = {"from_attributes": True}
