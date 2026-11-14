"""F-29: the personnel data of the personnel file that HR keeps for reference (not exported): the structured work permit,
which items of a person's data are still missing, and what of it is about to expire."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

# a permit with no end date is normal only for these (settlement permit / permanent EU residence)
UNLIMITED_PERMITS = {"settlement_permit"}

# what the roster's 「资料」 column checks for own employees (suppliers keep their people's data themselves)
PROFILE_ITEMS = (
    ("birth_date", "出生日期"), ("address", "住址"), ("id_number", "证件号"), ("id_valid_until", "证件有效期"),
    ("tax_id", "税号"), ("tax_class", "税级"), ("social_security_no", "社保号"), ("health_insurance", "医保"),
    ("iban", "IBAN"), ("permit_type", "工作许可"),
)
EXPIRY_WINDOW = timedelta(days=60)


def permit_status(emp, today: date) -> Optional[str]:
    """The work permit status from the structured fields, or None when they are not filled (then the uploaded permit
    documents decide, as before F-29)."""
    if not getattr(emp, "permit_type", None):
        return None
    if emp.permit_type == "not_required":
        return "not_required"
    if emp.permit_work_allowed == "no":
        return "not_allowed"
    if emp.permit_valid_until is None:
        return "valid" if emp.permit_type in UNLIMITED_PERMITS else "review"
    return "valid" if emp.permit_valid_until >= today else "expired"


def permit_covers(emp, day: date) -> Optional[bool]:
    """Does the structured permit allow work on ``day``? None when it is not filled in."""
    status = permit_status(emp, day)
    if status is None:
        return None
    return status in {"not_required", "valid"}


def profile_missing(emp) -> Optional[list[str]]:
    """The items of an own employee's personnel data that are still empty; None for supplier staff."""
    if (getattr(emp, "source_type", None) or "own") != "own":
        return None
    missing = [label for field, label in PROFILE_ITEMS if getattr(emp, field, None) in (None, "")]
    if emp.permit_type and emp.permit_type != "not_required" and emp.permit_valid_until is None \
            and emp.permit_type not in UNLIMITED_PERMITS:
        missing.append("许可有效期")
    return missing


def expiring_items(emp, today: date) -> list[str]:
    """ID card / permit dates that end within the 60-day window (or have ended)."""
    out = []
    for field, label in (("id_valid_until", "证件"), ("permit_valid_until", "工作许可")):
        value = getattr(emp, field, None)
        if value is not None and value <= today + EXPIRY_WINDOW:
            out.append(label)
    return out
