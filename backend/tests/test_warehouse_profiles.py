from copy import deepcopy

import pytest

from backend.services.warehouse_profiles import (
    PROFILE_DEFAULTS,
    make_versioned_profile,
    profile_settings,
    validate_profile,
)


def test_default_capture_profile_keeps_triparty_and_subcontract_boundary():
    profile = validate_profile("capture_profile", None)
    assert set(profile["required_confirmations"]) == {"worker", "client", "employer"}
    assert profile["subcontractor_scope"] == "delivery_evidence_only"


def test_capture_profile_rejects_removing_triparty_confirmation():
    payload = deepcopy(PROFILE_DEFAULTS["capture_profile"])
    payload["required_confirmations"] = ["worker", "employer"]
    with pytest.raises(ValueError, match="三方状态"):
        validate_profile("capture_profile", payload)


def test_capture_profile_rejects_personnel_control_for_subcontractor():
    payload = deepcopy(PROFILE_DEFAULTS["capture_profile"])
    payload["subcontractor_scope"] = "personnel_management"
    with pytest.raises(ValueError, match="分包项目"):
        validate_profile("capture_profile", payload)


def test_export_profile_default_must_be_permitted():
    payload = deepcopy(PROFILE_DEFAULTS["client_export_profile"])
    payload["default_granularity"] = "daily_operation"
    payload["allowed_granularities"] = ["summary"]
    with pytest.raises(ValueError, match="default_granularity"):
        validate_profile("client_export_profile", payload)


def test_capture_profile_rejects_invalid_required_fields():
    payload = deepcopy(PROFILE_DEFAULTS["capture_profile"])
    payload["required_fields"] = {"time": "start", "piece": []}
    with pytest.raises(ValueError, match="required_fields"):
        validate_profile("capture_profile", payload)


def test_client_export_requires_xlsx_or_pdf():
    payload = deepcopy(PROFILE_DEFAULTS["client_export_profile"])
    payload["formats"] = ["csv"]
    with pytest.raises(ValueError, match="XLSX 或 PDF"):
        validate_profile("client_export_profile", payload)


def test_settlement_profile_requires_total_amount_field():
    payload = deepcopy(PROFILE_DEFAULTS["settlement_profile"])
    payload["visible_fields"] = ["warehouse", "hours"]
    with pytest.raises(ValueError, match="client_amount"):
        validate_profile("settlement_profile", payload)


def test_profile_update_keeps_previous_snapshot():
    previous_settings = validate_profile("settlement_profile", None)
    previous = make_versioned_profile(None, "settlement_profile", previous_settings, "admin")
    updated_settings = deepcopy(previous_settings)
    updated_settings["detail_mode"] = "line"
    updated = make_versioned_profile(previous, "settlement_profile", validate_profile("settlement_profile", updated_settings), "admin")
    assert updated["version"] == 2
    assert updated["history"][0]["settings"]["detail_mode"] == "summary"
    assert profile_settings(updated, "settlement_profile")["detail_mode"] == "line"
