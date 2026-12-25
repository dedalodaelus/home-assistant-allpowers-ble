"""Capability-aware guided HIL tier-plan tests."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.allpowers_ble.device_client.model_support import (
    MODEL_FEATURE_PROFILES,
)
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    identify_model,
    model_feature_capability,
)
from scripts.hil._evidence.schema.plan_contract import PUBLIC_GUIDED_STEP_IDS
from scripts.hil.guided import build_tier_plan


def _capabilities(profile_id: str) -> dict[str, Any]:
    profile = MODEL_FEATURE_PROFILES[profile_id]
    features = {
        feature.value: {
            "physical_presence": declaration.physical_presence.value,
            "production_authorized": declaration.production_authorized,
            "candidate_hil_eligible": declaration.hil_candidate_eligible,
            "runtime_ready": True,
        }
        for feature, declaration in profile.features.items()
    }
    return {
        "schema_version": 2,
        "model": profile.model,
        "profile": profile.profile,
        "hardware_revision": profile.hardware_revision,
        "firmware_revision": profile.firmware_evidence,
        "verified": profile_id == "r600-hw-0.3",
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 1,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": profile_id == "r600-hw-0.3",
            "write_settings_controls": profile_id == "r600-hw-0.3",
        },
        "features": features,
    }


def _controls(profile_id: str) -> dict[str, Any]:
    profile = MODEL_FEATURE_PROFILES[profile_id]
    names = {
        "ac_output": "ac_output",
        "dc_output": "dc_output",
        "light_output": "light",
        "eco_mode": "eco_mode",
        "work_mode": "work_mode",
        "eco_timeout": "eco_timeout",
        "car_charger": "car_charger",
    }
    result = {}
    for feature, control in names.items():
        declaration = profile.features[
            next(key for key in profile.features if key.value == feature)
        ]
        absent = declaration.physical_presence.value == "absent"
        result[control] = {
            "available": not absent,
            "state": "off",
            "eligible": declaration.production_authorized,
        }
    return result


def _steps(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["id"]: step for step in plan["steps"]}


def test_bronze_uses_read_capability_for_real_profiles() -> None:
    for profile_id in ("r600-hw-0.3", "ap-r1500-lite-hw-0.1-evidence"):
        plan = build_tier_plan(
            "bronze",
            _capabilities(profile_id),
            _controls(profile_id),
            observed_route=None,
        )

        steps = _steps(plan)
        assert steps["read_only_probe"]["eligibility"] == "eligible"
        assert steps["physical_plausibility_observation"]["eligibility"] == "eligible"
        assert all(step["action"] != "write" for step in steps.values())


def test_r1500_lite_confirmed_absent_light_stays_not_applicable() -> None:
    profile_id = "ap-r1500-lite-hw-0.1-evidence"
    plan = build_tier_plan(
        "silver",
        _capabilities(profile_id),
        _controls(profile_id),
        observed_route=None,
    )

    light = _steps(plan)["light_output_cycle"]
    assert light["eligibility"] == "not_applicable"
    assert light["action"] == "not_applicable"
    assert light["original_state"] is None
    assert light["target_state"] is None
    assert light["reasons"] == ["runtime profile substantiates physical absence"]


def test_r600_unknown_outputs_and_settings_remain_blocked() -> None:
    plan = build_tier_plan(
        "gold",
        _capabilities("r600-hw-0.3"),
        _controls("r600-hw-0.3"),
        observed_route="active_proxy",
    )

    steps = _steps(plan)
    assert steps["ac_output_cycle"]["eligibility"] == "blocked"
    assert (
        "physical presence is unknown or unreviewed"
        in steps["ac_output_cycle"]["reasons"]
    )
    assert steps["eco_mode_reversal"]["eligibility"] == "blocked"
    assert (
        "physical presence is unknown or unreviewed"
        in steps["eco_mode_reversal"]["reasons"]
    )
    assert steps["guarded_recovery"]["eligibility"] == "eligible"
    assert "soak_24h" not in steps


def test_gold_only_plans_car_charger_exclusion_with_verified_safe_disable() -> None:
    capabilities = _capabilities("r600-hw-0.3")
    capabilities["capabilities"]["car_charger_enabled"] = False
    controls = _controls("r600-hw-0.3")
    controls["car_charger"]["available"] = False
    controls["car_charger"]["availability_verified"] = True

    plan = build_tier_plan(
        "gold",
        capabilities,
        controls,
        observed_route="active_proxy",
    )

    exclusion = _steps(plan)["car_charger_reversal"]
    assert exclusion["physical_presence"] == "unknown"
    assert exclusion["action"] == "exclude"
    assert exclusion["eligibility"] == "review_required"
    assert exclusion["safe_disable_proof"] == {
        "runtime_option_enabled": False,
        "normal_control_available": False,
    }


def test_gold_does_not_exclude_enabled_or_available_car_charger() -> None:
    capabilities = _capabilities("r600-hw-0.3")
    capabilities["capabilities"]["car_charger_enabled"] = True
    controls = _controls("r600-hw-0.3")
    controls["car_charger"]["available"] = False
    controls["car_charger"]["availability_verified"] = True

    plan = build_tier_plan(
        "gold",
        capabilities,
        controls,
        observed_route="active_proxy",
    )
    assert _steps(plan)["car_charger_reversal"]["action"] == "write"
    assert _steps(plan)["car_charger_reversal"]["eligibility"] == "blocked"


def test_gold_does_not_exclude_car_charger_without_verified_control_availability() -> (
    None
):
    capabilities = _capabilities("r600-hw-0.3")
    capabilities["capabilities"]["car_charger_enabled"] = False
    controls = _controls("r600-hw-0.3")
    controls["car_charger"]["available"] = False
    controls["car_charger"]["availability_verified"] = False

    plan = build_tier_plan(
        "gold",
        capabilities,
        controls,
        observed_route="active_proxy",
    )

    exclusion = _steps(plan)["car_charger_reversal"]
    assert exclusion["action"] == "write"
    assert exclusion["eligibility"] == "blocked"
    assert exclusion["safe_disable_proof"] is None


def test_verified_r600_inventory_preflight_unlocks_acquisition_without_qualification() -> (
    None
):
    support = identify_model("R600", hardware_version="0.3", raw_hardware_version=0x03)
    features = {
        feature.value: {
            "physical_presence": model_feature_capability(
                support, feature
            ).physical_presence.value,
            "production_authorized": model_feature_capability(
                support, feature
            ).production_authorized,
            "candidate_hil_eligible": model_feature_capability(
                support, feature
            ).hil_candidate_eligible,
            "runtime_ready": True,
        }
        for feature in ModelFeature
    }
    capabilities = _capabilities("r600-hw-0.3")
    capabilities["features"] = features
    controls = _controls("r600-hw-0.3")
    from scripts.hil.cli import _collect_physical_inventory_preflight

    prompts: list[str] = []

    def prompt(message: str, **_kwargs: Any) -> str:
        prompts.append(message)
        return "PRESENT"

    inventory = _collect_physical_inventory_preflight(
        capabilities, controls, prompt=prompt
    )
    assert len(prompts) == 7
    assert all("R600 0.3" in prompt for prompt in prompts)

    blocked = build_tier_plan(
        "gold", capabilities, controls, observed_route="local_adapter"
    )
    assert _steps(blocked)["ac_output_cycle"]["eligibility"] == "blocked"

    plan = build_tier_plan(
        "gold",
        capabilities,
        controls,
        observed_route="local_adapter",
        inventory_preflight=inventory,
    )
    steps = _steps(plan)
    for step_id in (
        "ac_output_cycle",
        "dc_output_cycle",
        "light_output_cycle",
        "eco_mode_reversal",
        "work_mode_reversal",
        "eco_timeout_reversal",
        "car_charger_reversal",
    ):
        assert steps[step_id]["eligibility"] == "eligible"
        assert steps[step_id]["inventory_preflight"] == "operator_inspected_present"
        assert steps[step_id]["physical_presence"] == "unknown"
        assert steps[step_id]["outcome"] == "pending"
    assert plan["physical_inventory_preflight"]["source"] == (
        "operator_physical_inspection"
    )


def test_inventory_preflight_cannot_override_absent_or_unauthorized_feature() -> None:
    profile_id = "ap-r1500-lite-hw-0.1-evidence"
    capabilities = _capabilities(profile_id)
    plan = build_tier_plan(
        "silver",
        capabilities,
        _controls(profile_id),
        observed_route="local_adapter",
        inventory_preflight={
            "light_output": {
                "outcome": "present",
                "basis": "operator_physical_inspection",
            },
            "ac_output": {
                "outcome": "present",
                "basis": "operator_physical_inspection",
            },
        },
    )
    steps = _steps(plan)
    assert steps["light_output_cycle"]["eligibility"] == "not_applicable"
    assert steps["ac_output_cycle"]["eligibility"] == "blocked"


def test_candidate_eligibility_does_not_replace_backend_grant() -> None:
    capabilities = _capabilities("r600-hw-0.3")
    feature = capabilities["features"]["ac_output"]
    feature["physical_presence"] = "present"
    feature["production_authorized"] = False
    feature["candidate_hil_eligible"] = True
    controls = _controls("r600-hw-0.3")
    controls["ac_output"]["eligible"] = False

    plan = build_tier_plan(
        "silver", capabilities, controls, observed_route="local_adapter"
    )

    ac_step = _steps(plan)["ac_output_cycle"]
    assert ac_step["eligibility"] == "blocked"
    assert any(
        "single-use backend HIL grant" in reason for reason in ac_step["reasons"]
    )


def test_candidate_fresh_preflight_is_separate_from_production_authorization() -> None:
    capabilities = _capabilities("r600-hw-0.3")
    capabilities.update(
        schema_version=2,
        session_generation=12,
    )
    capabilities["features"]["ac_output"].update(
        physical_presence="present",
        production_authorized=False,
        candidate_hil_eligible=True,
    )
    controls = _controls("r600-hw-0.3")
    controls["ac_output"].update(
        available=True,
        state="off",
        eligible=False,
        candidate_eligible=True,
    )

    plan = build_tier_plan(
        "silver", capabilities, controls, observed_route="local_adapter"
    )

    step = _steps(plan)["ac_output_cycle"]
    assert step["eligibility"] == "blocked"
    assert step["reasons"] == ["candidate needs a fresh, single-use backend HIL grant"]


def test_route_is_required_for_writes_but_not_bronze_read_only_probe() -> None:
    profile_id = "ap-r1500-lite-hw-0.1-evidence"
    capabilities = _capabilities(profile_id)
    capabilities["features"]["ac_output"]["physical_presence"] = "present"
    capabilities["features"]["ac_output"]["production_authorized"] = True
    controls = _controls(profile_id)
    controls["ac_output"]["eligible"] = True

    plan = build_tier_plan("silver", capabilities, controls, observed_route=None)

    steps = _steps(plan)
    assert steps["read_only_probe"]["eligibility"] == "eligible"
    assert steps["ac_output_cycle"]["eligibility"] == "blocked"
    assert (
        "connected GATT route has not been verified"
        in steps["ac_output_cycle"]["reasons"]
    )


def test_gold_minimum_output_remains_blocked_when_all_outputs_are_absent() -> None:
    profile_id = "ap-r1500-lite-hw-0.1-evidence"
    capabilities = _capabilities(profile_id)
    for feature in ("ac_output", "dc_output", "light_output"):
        capabilities["features"][feature]["physical_presence"] = "absent"

    plan = build_tier_plan(
        "gold", capabilities, _controls(profile_id), observed_route="local_adapter"
    )

    requirement = _steps(plan)["minimum_output_requirement"]
    assert requirement["eligibility"] == "blocked"
    assert requirement["reasons"] == [
        "tier requires a basic output PASS; all declared outputs are absent"
    ]


def test_present_authorized_output_requirement_waits_for_route_and_pass() -> None:
    profile_id = "ap-r1500-lite-hw-0.1-evidence"
    capabilities = _capabilities(profile_id)
    capabilities["features"]["ac_output"]["physical_presence"] = "present"
    capabilities["features"]["ac_output"]["production_authorized"] = True
    controls = _controls(profile_id)
    controls["ac_output"]["eligible"] = True

    plan = build_tier_plan("silver", capabilities, controls, observed_route=None)

    steps = _steps(plan)
    assert steps["ac_output_cycle"]["eligibility"] == "blocked"
    assert (
        "connected GATT route has not been verified"
        in steps["ac_output_cycle"]["reasons"]
    )
    requirement = steps["minimum_output_requirement"]
    assert requirement["eligibility"] == "eligible"
    assert requirement["outcome"] == "pending"
    assert requirement["reasons"] == [
        "minimum output requirement awaits a reviewed output PASS"
    ]


_OUTPUT_EVIDENCE = [
    "per-action consent",
    "same-session GATT transaction",
    "readback",
    "physical observation",
    "separate restore consent",
]
_SETTING_EVIDENCE = [
    "per-action consent",
    "same-session GATT transaction",
    "readback",
    "restore consent",
]
_BRONZE_PLAN = [
    (
        "read_only_probe",
        "telemetry",
        "read_only",
        ["fresh telemetry", "physical plausibility"],
    ),
    (
        "physical_plausibility_observation",
        "telemetry",
        "manual",
        ["separate operator observation", "fresh telemetry context"],
    ),
]
_SILVER_PLAN = [
    *_BRONZE_PLAN,
    ("ac_output_cycle", "ac_output", "write", _OUTPUT_EVIDENCE),
    ("dc_output_cycle", "dc_output", "write", _OUTPUT_EVIDENCE),
    ("light_output_cycle", "light_output", "write", _OUTPUT_EVIDENCE),
    (
        "basic_reconnect",
        "telemetry",
        "manual",
        ["fresh telemetry", "verified route", "physical confirmation"],
    ),
]
_GOLD_PLAN = [
    *_SILVER_PLAN,
    ("eco_mode_reversal", "eco_mode", "write", _SETTING_EVIDENCE),
    ("work_mode_reversal", "work_mode", "write", _SETTING_EVIDENCE),
    ("eco_timeout_reversal", "eco_timeout", "write", _SETTING_EVIDENCE),
    ("car_charger_reversal", "car_charger", "write", _SETTING_EVIDENCE),
    (
        "guarded_recovery",
        "telemetry",
        "manual",
        ["checkpoint", "verified route", "physical confirmation"],
    ),
]
_PlanRow = tuple[str, str, str, list[str]]
_REQUIREMENT: _PlanRow = ("minimum_output_requirement", "output", "requirement", [])


@pytest.mark.parametrize(
    ("tier", "expected"),
    [
        ("bronze", _BRONZE_PLAN),
        ("silver", [*_SILVER_PLAN, _REQUIREMENT]),
        ("gold", [*_GOLD_PLAN, _REQUIREMENT]),
    ],
)
def test_tier_plan_declares_ordered_steps_and_evidence(
    tier: str, expected: list[_PlanRow]
) -> None:
    profile_id = "r600-hw-0.3"
    plan = build_tier_plan(
        tier,
        _capabilities(profile_id),
        _controls(profile_id),
        observed_route="local_adapter",
    )

    assert [
        (step["id"], step["feature"], step["action"], step["required_evidence"])
        for step in plan["steps"]
    ] == expected


def test_gold_plan_spans_public_vocabulary_and_unknown_tiers_fail() -> None:
    profile_id = "r600-hw-0.3"
    plan = build_tier_plan(
        "gold", _capabilities(profile_id), _controls(profile_id), observed_route=None
    )

    assert {step["id"] for step in plan["steps"]} == PUBLIC_GUIDED_STEP_IDS
    assert PUBLIC_GUIDED_STEP_IDS == {step for step, *_ in _GOLD_PLAN} | {
        "minimum_output_requirement"
    }
    with pytest.raises(ValueError, match="tier must be"):
        build_tier_plan("platinum", None, None, observed_route=None)
