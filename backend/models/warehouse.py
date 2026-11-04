from __future__ import annotations
from datetime import datetime
from typing import Any, Optional
from sqlalchemy import JSON, String, Integer, Float, Text
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base

# 每个仓的 WMS 模式（docs/HR与WMS仓库打通方案.md 2.2）：
#   none   不用 WMS（甲方用自己的系统，我们只派人）
#   labour 只记作业（卸柜场、项目现场：PDA 接任务、计件、拍照，不管库存）
#   hub    作业中枢（甲方或其仓库方的系统给我们发工单，库存在对方系统里）
#   stock  自营仓（暂不开放）：我们没有自己的仓（0.10 / K14）；新仓和改模式都不能选（routers/warehouses.py 422），
#          已有的 stock 仓照常同步，按 WMS 的模式切换报告转成 hub。代码保留，以后有自营仓再开
WMS_MODES = ("none", "labour", "hub", "stock")
WMS_MODE_LABELS = {"none": "不用 WMS", "labour": "只记作业", "hub": "作业中枢", "stock": "自营仓（暂不开放）"}


class Warehouse(Base):
    __tablename__ = "warehouses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    zone: Mapped[Optional[str]] = mapped_column(String(20))
    address: Mapped[Optional[str]] = mapped_column(String(200))
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_radius_m: Mapped[int] = mapped_column(Integer, nullable=False, default=1000)
    manager: Mapped[Optional[str]] = mapped_column(String(100))
    phone: Mapped[Optional[str]] = mapped_column(String(30))
    biz_line: Mapped[Optional[str]] = mapped_column(String(10))
    client_settlement_type: Mapped[Optional[str]] = mapped_column(String(20))
    rate_hourly: Mapped[Optional[float]] = mapped_column(Float)
    rate_load_20gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_unload_20gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_load_40gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_unload_40gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_45hc: Mapped[Optional[float]] = mapped_column(Float)

    # Versioned, warehouse-specific recording and disclosure profiles.
    capture_profile: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    client_export_profile: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    settlement_profile: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    # WMS_MODES; decides whether HR may 开通 a WMS tenant for this warehouse and which locations the WMS seeds
    wms_mode: Mapped[str] = mapped_column(String(10), nullable=False, default="none")
    # 组织层级 (services/org.py): warehouse (a client site, NULL = warehouse) or office — the clock point of the office tier;
    # an office has no region, no WMS, no client, no work package and no dispatch
    site_type: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, default="warehouse")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
