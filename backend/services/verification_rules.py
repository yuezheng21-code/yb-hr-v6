"""Deterministic rules shared by the verification API and its tests."""
from __future__ import annotations

from typing import Any


def next_case_status(worker_status: str, client_status: str, employer_status: str = "pending") -> str:
    """client_status 'not_applicable' (Werk / Dienst, 0.8): only the worker and the employer take part."""
    if employer_status in {"confirmed", "resolved"}:
        return "closed"
    if worker_status == "disputed" or client_status == "disputed":
        return "disputed"
    if worker_status == "confirmed" and client_status in {"confirmed", "not_applicable"}:
        return "awaiting_employer"
    return "pending"


def reconciliation_signals(
    kind: str,
    source: dict[str, Any],
    worker: dict[str, Any] | None,
    client: dict[str, Any] | None,
    employer: dict[str, Any] | None,
    audience: str = "internal",
) -> list[dict[str, str | float]]:
    """Return review prompts without changing values or deciding which party is right."""
    worker = worker or {}
    client = client or {}
    employer = employer or {}
    signals: list[dict[str, str | float]] = []

    def add(left: int | float | None, right: int | float | None, label: str, private: bool = False) -> None:
        if private and audience == "client":
            return
        a, b = left, right
        if a is None or b is None:
            return
        delta = round(float(a) - float(b), 2)
        if abs(delta) >= 0.01:
            unit = "小时" if kind == "time" else (source.get("unit") or "件")
            signals.append({"code": label, "delta": delta, "message": f"{label}，差 {abs(delta):g} {unit}；请按合同口径复核"})

    if kind == "time":
        add(worker.get("actual_hours"), source.get("reported_hours"), "工人确认工时与源记录不一致", private=True)
        add(client.get("billable_hours"), source.get("reported_hours"), "甲方可计费工时与源记录不一致")
        add(employer.get("payable_hours"), worker.get("actual_hours"), "员工应付工时与工人确认值不一致", private=True)
    else:
        add(worker.get("completed_qty"), source.get("reported_qty"), "工人确认产量与源记录不一致", private=True)
        add(client.get("accepted_qty"), source.get("reported_qty"), "甲方验收量与源记录不一致")
        add(employer.get("payable_qty"), worker.get("completed_qty"), "工资计件量与工人确认量不一致", private=True)
    return signals


def validate_payload(kind: str, side: str, payload: dict[str, Any]) -> dict[str, int | float]:
    allowed = {
        ("time", "worker"): {"actual_hours": (0, 24), "break_minutes": (0, 1440)},
        ("time", "client"): {"billable_hours": (0, 24)},
        ("time", "employer"): {"payable_hours": (0, 24), "billable_hours": (0, 24)},
        ("piece", "worker"): {"completed_qty": (0, 1_000_000_000)},
        ("piece", "client"): {
            "accepted_qty": (0, 1_000_000_000),
            "rejected_qty": (0, 1_000_000_000),
            "rework_qty": (0, 1_000_000_000),
        },
        ("piece", "employer"): {"payable_qty": (0, 1_000_000_000)},
    }
    fields = allowed.get((kind, side))
    if fields is None:
        raise ValueError("Unknown verification kind or party")
    if not isinstance(payload, dict) or set(payload) - set(fields):
        raise ValueError("Payload contains fields this party cannot confirm")

    clean: dict[str, int | float] = {}
    for key, value in payload.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} must be a number")
        low, high = fields[key]
        if value < low or value > high:
            raise ValueError(f"{key} is outside the allowed range")
        clean[key] = value
    return clean
