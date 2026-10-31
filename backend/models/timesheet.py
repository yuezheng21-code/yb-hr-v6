from __future__ import annotations
from datetime import date, datetime, time as dt_time
from typing import Optional
from sqlalchemy import String, Integer, Float, Boolean, Text, Date, Time, ForeignKey, Index
from sqlalchemy.types import TypeDecorator
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class TimeText(TypeDecorator):
    """Store clock strings as SQL TIME values and return HH:MM for existing API clients."""
    impl = Time
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or isinstance(value, dt_time):
            return value
        text_value = str(value).strip()
        if not text_value:
            return None  # a cleared <input type="time"> sends ""
        parts = text_value.split(":")
        try:
            hour, minute = int(parts[0]), int(parts[1])
            second = int(parts[2]) if len(parts) > 2 else 0
            return dt_time(hour, minute, second)
        except (ValueError, IndexError) as exc:
            raise ValueError(f"Invalid time value: {value!r}") from exc

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, dt_time):
            return value.strftime("%H:%M")
        return str(value)


class Timesheet(Base):
    __tablename__ = "timesheets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts_no: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)

    # Employee reference
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    emp_no: Mapped[str] = mapped_column(String(20), nullable=False)
    emp_name: Mapped[str] = mapped_column(String(100), nullable=False)
    emp_grade: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)

    # Row-level security fields
    source_type: Mapped[str] = mapped_column(String(10), default="own")  # own/supplier
    supplier_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=True, index=True)
    biz_line: Mapped[str] = mapped_column(String(10), default="渊博")

    # Optional normalized anchors; legacy records remain valid during migration.
    work_package_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_packages.id"), nullable=True, index=True
    )
    work_assignment_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_assignments.id"), nullable=True, index=True
    )

    # Work info
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    start_time: Mapped[Optional[str]] = mapped_column(TimeText())  # "08:00", stored as SQL TIME
    end_time: Mapped[Optional[str]] = mapped_column(TimeText())    # "16:00", stored as SQL TIME
    hours: Mapped[float] = mapped_column(Float, default=0.0)
    break_minutes: Mapped[int] = mapped_column(Integer, default=0)

    # Settlement
    settlement_type: Mapped[str] = mapped_column(String(20), default="hourly")  # hourly/piece/hourly_kpi/container
    base_rate: Mapped[float] = mapped_column(Float, default=0.0)
    kpi_ratio: Mapped[float] = mapped_column(Float, default=0.0)    # for hourly_kpi
    pieces: Mapped[int] = mapped_column(Integer, default=0)         # for piece
    piece_rate: Mapped[float] = mapped_column(Float, default=0.0)   # for piece

    # Amounts
    amount_hourly: Mapped[float] = mapped_column(Float, default=0.0)
    amount_piece: Mapped[float] = mapped_column(Float, default=0.0)
    amount_kpi: Mapped[float] = mapped_column(Float, default=0.0)
    amount_bonus: Mapped[float] = mapped_column(Float, default=0.0)    # shift bonus
    amount_deduction: Mapped[float] = mapped_column(Float, default=0.0)
    amount_total: Mapped[float] = mapped_column(Float, default=0.0)
    # 在哪个月的工资里结算了（月度锁定时写入）；空 = 还没结算，迟到的工时自动进下一个开放的月份
    paid_period: Mapped[Optional[str]] = mapped_column(String(7), index=True)

    # Container reference (optional)
    container_no: Mapped[Optional[str]] = mapped_column(String(30))
    container_type: Mapped[Optional[str]] = mapped_column(String(10))  # 20GP/40GP/45HC/LKW
    load_type: Mapped[Optional[str]] = mapped_column(String(10))       # load/unload
    group_no: Mapped[Optional[str]] = mapped_column(String(20))
    is_cross_warehouse: Mapped[bool] = mapped_column(Boolean, default=False)

    # Approval flow: draft → wh_pending → fin_pending → booked | rejected
    approval_status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    wh_approver: Mapped[Optional[str]] = mapped_column(String(100))
    wh_approved_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    fin_approver: Mapped[Optional[str]] = mapped_column(String(100))
    fin_approved_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    reject_reason: Mapped[Optional[str]] = mapped_column(Text)

    notes: Mapped[Optional[str]] = mapped_column(Text)
    # How the row came into being: manual / clock (drafted from clock bookings) / container
    origin: Mapped[Optional[str]] = mapped_column(String(20), default="manual")
    # ArbZG findings recorded with the entry (JSON list) and the reason given when saving anyway
    arbzg_flags: Mapped[Optional[str]] = mapped_column(Text)
    arbzg_ack_reason: Mapped[Optional[str]] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
