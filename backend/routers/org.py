"""组织层级 metadata for the pages (services/org.py): the regions, the tiers and which role belongs to which tier."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.services import org

router = APIRouter(prefix="/api/v1/org", tags=["organisation"])


@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    """Any signed-in account: names only, nothing about people."""
    return {"regions": org.regions(), "departments": org.departments(), "tiers": {t: org.TIER_LABELS[t] for t in org.TIERS},
            "role_tiers": org.ROLE_TIER, "site_types": org.SITE_TYPES, "places": org.PLACE_LABELS,
            "exempt_roles": sorted(org.EXEMPT_ROLES), "my_tier": org.tier_of_role(user.role)}
