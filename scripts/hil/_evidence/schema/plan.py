"""Strict schema validation for already-public guided tier plans."""

from __future__ import annotations

from typing import Any

from ...tier_contract import PUBLIC_STEP_FEATURES, TIER_REQUIRED_STEP_IDS
from .common import _is_public_model, _is_public_version
from .plan_contract import (
    GUIDED_PLAN_REASONS,
    PHYSICAL_INVENTORY_FEATURES,
    PUBLIC_GUIDED_STEP_IDS,
)

_PUBLIC_FEATURES = {
    "telemetry",
    "ac_output",
    "dc_output",
    "light_output",
    "eco_mode",
    "work_mode",
    "eco_timeout",
    "car_charger",
    "output",
    "unknown",
}
_PUBLIC_ACTIONS = {
    "read_only",
    "manual",
    "write",
    "not_applicable",
    "exclude",
    "unknown",
}
_PUBLIC_STEP_IDS = PUBLIC_GUIDED_STEP_IDS
_INVENTORY_FEATURES = PHYSICAL_INVENTORY_FEATURES
_SAFE_REASONS = GUIDED_PLAN_REASONS
_EXCLUSION_REASON = "optional control is disabled by policy and its normal HA control is unavailable; explicit review is required"
_INVENTORY_REASON = "operator physical-inventory preflight permits acquisition only; independent review is still required"


def _valid_plan_envelope(value: dict[str, Any]) -> bool:
    required = {
        "schema_version",
        "requested_tier",
        "attained_tier",
        "review_state",
        "device",
        "operator_actions_estimate",
        "steps",
    }
    optional = {"execution_tier", "physical_inventory_preflight"}
    if (
        required - set(value)
        or set(value) - required - optional
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or not isinstance(value.get("requested_tier"), str)
        or value["requested_tier"] not in {"bronze", "silver", "gold"}
        or value.get("attained_tier") is not None
        or value.get("review_state") != "pending"
        or type(value.get("operator_actions_estimate")) is not int
        or not 0 <= value["operator_actions_estimate"] <= 128
        or not isinstance(value.get("steps"), list)
        or len(value["steps"]) > 32
    ):
        return False
    execution_tier = value.get("execution_tier", value["requested_tier"])
    return (
        isinstance(execution_tier, str)
        and execution_tier in {"bronze", "silver", "gold"}
        and not (
            "execution_tier" in value and execution_tier == value["requested_tier"]
        )
    )


def _valid_plan_device(device: Any) -> bool:
    if (
        not isinstance(device, dict)
        or set(device)
        != {"model", "hardware_revision", "firmware_revision", "verified_route"}
        or not isinstance(device.get("model"), str)
        or (device["model"] != "unknown" and not _is_public_model(device["model"]))
        or (
            device.get("hardware_revision") is not None
            and not _is_public_version(device["hardware_revision"])
        )
        or (
            device.get("firmware_revision") is not None
            and not _is_public_version(device["firmware_revision"])
        )
    ):
        return False
    route = device.get("verified_route")
    return route is None or (
        isinstance(route, str) and route in {"local_adapter", "active_proxy"}
    )


def _inventory_features(value: dict[str, Any]) -> tuple[bool, set[str] | None]:
    if "physical_inventory_preflight" not in value:
        return False, set()
    inventory = value["physical_inventory_preflight"]
    if (
        not isinstance(inventory, dict)
        or set(inventory) != {"source", "features"}
        or inventory.get("source") != "operator_physical_inspection"
        or not isinstance(inventory.get("features"), dict)
        or set(inventory["features"]) - _INVENTORY_FEATURES
    ):
        return True, None
    features = set()
    for feature, inspection in inventory["features"].items():
        if (
            not isinstance(inspection, dict)
            or set(inspection) != {"outcome", "basis"}
            or inspection.get("outcome") != "present"
            or inspection.get("basis") != "operator_physical_inspection"
        ):
            return True, None
        features.add(feature)
    return True, features


def _valid_public_step_fields(step: Any) -> bool:
    base_fields = {
        "id",
        "feature",
        "eligibility",
        "action",
        "physical_presence",
        "outcome",
        "reasons",
        "human_review",
    }
    optional_fields = {"safe_disable_proof", "inventory_preflight"}
    if (
        not isinstance(step, dict)
        or base_fields - set(step)
        or set(step) - base_fields - optional_fields
    ):
        return False
    return (
        isinstance(step.get("id"), str)
        and step["id"] in _PUBLIC_STEP_IDS
        and isinstance(step.get("feature"), str)
        and step["feature"] in _PUBLIC_FEATURES
        and isinstance(step.get("action"), str)
        and step["action"] in _PUBLIC_ACTIONS
        and isinstance(step.get("eligibility"), str)
        and step["eligibility"]
        in {
            "eligible",
            "blocked",
            "not_applicable",
            "pending_authorization",
            "review_required",
        }
        and isinstance(step.get("physical_presence"), str)
        and step["physical_presence"] in {"present", "absent", "unknown"}
        and step.get("outcome") == "pending"
        and step.get("human_review") == "pending"
        and isinstance(step.get("reasons"), list)
        and all(
            isinstance(reason, str) and reason in _SAFE_REASONS
            for reason in step["reasons"]
        )
    )


def _valid_exclusion_step(step: dict[str, Any]) -> bool:
    exclusion = step.get("action") == "exclude"
    if step.get("eligibility") != "review_required" and not exclusion:
        return "safe_disable_proof" not in step
    return (
        step.get("id") == "car_charger_reversal"
        and step.get("feature") == "car_charger"
        and step.get("physical_presence") == "unknown"
        and step.get("eligibility") == "review_required"
        and exclusion
        and step.get("safe_disable_proof")
        == {"runtime_option_enabled": False, "normal_control_available": False}
        and _EXCLUSION_REASON in step["reasons"]
    )


def _valid_step_inventory(
    step: dict[str, Any], inventory_present: bool, inventory_features: set[str]
) -> tuple[bool, str | None]:
    status = step.get("inventory_preflight")
    feature = step.get("feature")
    if inventory_present and status is None and feature != "output":
        return False, None
    if status is not None and (
        not isinstance(status, str)
        or status not in {"operator_inspected_present", "not_required", "unknown"}
    ):
        return False, None
    if status == "operator_inspected_present":
        valid = (
            inventory_present
            and feature in _INVENTORY_FEATURES
            and feature in inventory_features
            and step.get("physical_presence") == "unknown"
            and _INVENTORY_REASON in step["reasons"]
        )
        return valid, feature if valid else None
    if inventory_present and feature in inventory_features:
        return False, None
    if _INVENTORY_REASON in step["reasons"]:
        return False, None
    if "inventory_preflight" in step and (not inventory_present or status is None):
        return False, None
    return True, None


def _valid_public_steps(
    steps: list[Any], inventory_present: bool, inventory_features: set[str]
) -> bool:
    projected_features: set[str] = set()
    for step in steps:
        if not _valid_public_step_fields(step):
            return False
        if not _valid_exclusion_step(step):
            return False
        valid, feature = _valid_step_inventory(
            step, inventory_present, inventory_features
        )
        if not valid:
            return False
        if feature is not None:
            projected_features.add(feature)
    return not inventory_present or projected_features == inventory_features


def _valid_declared_steps(value: dict[str, Any]) -> bool:
    """Require exactly the unique, correctly labelled steps of the plan's tier.

    The effective tier is ``execution_tier`` when present, as a refreshed plan
    is rebuilt for it. Every released schema-v1 producer has emitted exactly
    these declarations, so v1 enforces them without a new schema version.
    """
    tier = value.get("execution_tier", value["requested_tier"])
    ids = [step["id"] for step in value["steps"]]
    return (
        len(ids) == len(set(ids))
        and set(ids) == TIER_REQUIRED_STEP_IDS[tier]
        and all(
            step["feature"] == PUBLIC_STEP_FEATURES[step["id"]]
            for step in value["steps"]
        )
    )


def _valid_public_tier_plan(value: Any) -> bool:
    """Validate the public plan's exact representation without projecting it."""
    if not isinstance(value, dict) or not _valid_plan_envelope(value):
        return False
    if not _valid_plan_device(value.get("device")):
        return False
    inventory_present, inventory_features = _inventory_features(value)
    if inventory_features is None:
        return False
    return _valid_public_steps(
        value["steps"], inventory_present, inventory_features
    ) and _valid_declared_steps(value)
