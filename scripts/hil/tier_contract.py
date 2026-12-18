"""Public guided-tier evidence vocabulary, version 1.

This module is the single owner of the immutable identifiers and JSON scalar
contracts shared by guided plan generation, onboarding policy, public archive
schemas and review. It is deliberately free of package imports so that an
independent verifier can depend on it without depending on runtime decisions.

The values are frozen. Adding, removing or renaming a step, feature or state
value changes which public archives verify, so it requires an explicit schema
version and compatibility decision rather than an edit to a runtime table.
Membership in this vocabulary never grants execution permission: write
authorization remains with plan eligibility and the per-action backend grant.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, NamedTuple

OUTPUT_FEATURES = ("ac_output", "dc_output", "light_output")
SETTING_FEATURES = ("eco_mode", "work_mode", "eco_timeout", "car_charger")


class TierStep(NamedTuple):
    """One declared guided step; eligibility is decided when a plan is built."""

    step_id: str
    feature: str
    action: str
    required_evidence: tuple[str, ...]


_OUTPUT_EVIDENCE = (
    "per-action consent",
    "same-session GATT transaction",
    "readback",
    "physical observation",
    "separate restore consent",
)
_SETTING_EVIDENCE = (
    "per-action consent",
    "same-session GATT transaction",
    "readback",
    "restore consent",
)
BRONZE_STEPS = (
    TierStep(
        "read_only_probe",
        "telemetry",
        "read_only",
        ("fresh telemetry", "physical plausibility"),
    ),
    TierStep(
        "physical_plausibility_observation",
        "telemetry",
        "manual",
        ("separate operator observation", "fresh telemetry context"),
    ),
)
SILVER_ADDED_STEPS = (
    *(
        TierStep(f"{feature}_cycle", feature, "write", _OUTPUT_EVIDENCE)
        for feature in OUTPUT_FEATURES
    ),
    TierStep(
        "basic_reconnect",
        "telemetry",
        "manual",
        ("fresh telemetry", "verified route", "physical confirmation"),
    ),
)
GOLD_ADDED_STEPS = (
    *(
        TierStep(f"{feature}_reversal", feature, "write", _SETTING_EVIDENCE)
        for feature in SETTING_FEATURES
    ),
    TierStep(
        "guarded_recovery",
        "telemetry",
        "manual",
        ("checkpoint", "verified route", "physical confirmation"),
    ),
)
# Built dynamically from output facts, so it is required but not declared above.
MINIMUM_OUTPUT_STEP_ID = "minimum_output_requirement"
TIER_PLAN_STEPS: Mapping[str, tuple[TierStep, ...]] = MappingProxyType(
    {
        "bronze": BRONZE_STEPS,
        "silver": BRONZE_STEPS + SILVER_ADDED_STEPS,
        "gold": BRONZE_STEPS + SILVER_ADDED_STEPS + GOLD_ADDED_STEPS,
    }
)
TIER_REQUIRED_STEP_IDS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        tier: frozenset(step.step_id for step in steps)
        | (frozenset() if tier == "bronze" else {MINIMUM_OUTPUT_STEP_ID})
        for tier, steps in TIER_PLAN_STEPS.items()
    }
)
PUBLIC_GUIDED_STEP_IDS = TIER_REQUIRED_STEP_IDS["gold"]
MINIMUM_OUTPUT_FEATURE = "output"
# Declared feature of every public step, used to reject relabelled plan steps.
PUBLIC_STEP_FEATURES: Mapping[str, str] = MappingProxyType(
    {
        **{step.step_id: step.feature for step in TIER_PLAN_STEPS["gold"]},
        MINIMUM_OUTPUT_STEP_ID: MINIMUM_OUTPUT_FEATURE,
    }
)
# Output and setting steps whose single feature may be substantiated as absent.
GUIDED_STEP_FEATURES: Mapping[str, str] = MappingProxyType(
    {
        step.step_id: step.feature
        for step in SILVER_ADDED_STEPS + GOLD_ADDED_STEPS
        if step.action == "write"
    }
)
PHYSICAL_INVENTORY_FEATURES = frozenset(OUTPUT_FEATURES + SETTING_FEATURES)
# Kept as plain JSON-shaped values because stored plans are compared to them.
BRONZE_REQUIRED_STEP_CONTRACTS: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        step.step_id: MappingProxyType(
            {
                "feature": step.feature,
                "action": step.action,
                "required_evidence": list(step.required_evidence),
            }
        )
        for step in BRONZE_STEPS
    }
)

VERIFIED_ROUTES = frozenset({"local_adapter", "active_proxy"})
REQUESTED_ROUTES = frozenset({"auto", *VERIFIED_ROUTES})

FEATURE_STATE_VALUES: Mapping[str, frozenset[object]] = MappingProxyType(
    {
        **{feature: frozenset({"on", "off"}) for feature in OUTPUT_FEATURES},
        "eco_mode": frozenset({False, True}),
        "work_mode": frozenset({0, 1, 2}),
        "eco_timeout": frozenset({1, 2, 4, 6}),
        "car_charger": frozenset({False, True}),
    }
)
_FEATURE_STATE_TYPES: Mapping[str, type] = MappingProxyType(
    {
        **dict.fromkeys(OUTPUT_FEATURES, str),
        "eco_mode": bool,
        "work_mode": int,
        "eco_timeout": int,
        "car_charger": bool,
    }
)


def valid_feature_state(feature: object, value: object) -> bool:
    """Return whether a public feature state has the exact JSON scalar type.

    The exact type check precedes membership, so booleans and equal floats are
    never accepted for integer states and unhashable values are never probed.
    """
    if not isinstance(feature, str) or feature not in _FEATURE_STATE_TYPES:
        return False
    return (
        type(value) is _FEATURE_STATE_TYPES[feature]
        and value in FEATURE_STATE_VALUES[feature]
    )
