"""Strict schema validation for already-public guided tier plans."""

from __future__ import annotations

from typing import Any

from .evidence_schema import _is_public_model, _is_public_version


_PUBLIC_STEP_IDS = {
    "read_only_probe",
    "physical_plausibility_observation",
    "ac_output_cycle",
    "dc_output_cycle",
    "light_output_cycle",
    "basic_reconnect",
    "eco_mode_reversal",
    "work_mode_reversal",
    "eco_timeout_reversal",
    "car_charger_reversal",
    "guarded_recovery",
    "minimum_output_requirement",
}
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
_INVENTORY_FEATURES = {
    "ac_output",
    "dc_output",
    "light_output",
    "eco_mode",
    "work_mode",
    "eco_timeout",
    "car_charger",
}
_SAFE_REASONS = {
    "runtime profile substantiates physical absence",
    "physical presence is unknown or unreviewed",
    "read-only telemetry capability is unavailable",
    "fresh connected telemetry preflight is not ready",
    "no production write authorization or reviewed HIL candidate",
    "candidate needs a fresh, single-use backend HIL grant",
    "control state is unavailable",
    "fresh same-session capability preflight is not ready",
    "connected GATT route has not been verified",
    "minimum output requirement awaits a reviewed output PASS",
    "tier requires a basic output PASS; all declared outputs are absent",
    "no present, production-authorized or reviewed candidate output is available",
    "operator physical-inventory preflight permits acquisition only; independent review is still required",
    "optional control is disabled by policy and its normal HA control is unavailable; explicit review is required",
}
_EXCLUSION_REASON = "optional control is disabled by policy and its normal HA control is unavailable; explicit review is required"
_INVENTORY_REASON = "operator physical-inventory preflight permits acquisition only; independent review is still required"


def _valid_public_tier_plan(value: Any) -> bool:
    """Validate the public plan's exact representation without projecting it."""
    if not isinstance(value, dict):
        return False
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
    if (
        not isinstance(execution_tier, str)
        or execution_tier
        not in {
            "bronze",
            "silver",
            "gold",
        }
        or ("execution_tier" in value and execution_tier == value["requested_tier"])
    ):
        return False

    device = value.get("device")
    if (
        not isinstance(device, dict)
        or set(device)
        != {"model", "hardware_revision", "firmware_revision", "verified_route"}
        or not isinstance(device.get("model"), str)
        or device["model"] != "unknown"
        and not _is_public_model(device["model"])
        or device.get("hardware_revision") is not None
        and not _is_public_version(device["hardware_revision"])
        or device.get("firmware_revision") is not None
        and not _is_public_version(device["firmware_revision"])
        or (
            device.get("verified_route") is not None
            and (
                not isinstance(device["verified_route"], str)
                or device["verified_route"] not in {"local_adapter", "active_proxy"}
            )
        )
    ):
        return False

    inventory_present = "physical_inventory_preflight" in value
    inventory_features: set[str] = set()
    if inventory_present:
        inventory = value["physical_inventory_preflight"]
        if (
            not isinstance(inventory, dict)
            or set(inventory) != {"source", "features"}
            or inventory.get("source") != "operator_physical_inspection"
            or not isinstance(inventory.get("features"), dict)
            or set(inventory["features"]) - _INVENTORY_FEATURES
        ):
            return False
        for feature, inspection in inventory["features"].items():
            if (
                not isinstance(inspection, dict)
                or set(inspection) != {"outcome", "basis"}
                or inspection.get("outcome") != "present"
                or inspection.get("basis") != "operator_physical_inspection"
            ):
                return False
            inventory_features.add(feature)

    projected_inventory_features: set[str] = set()
    for step in value["steps"]:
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
        optional_step_fields = {"safe_disable_proof", "inventory_preflight"}
        if (
            not isinstance(step, dict)
            or base_fields - set(step)
            or set(step) - base_fields - optional_step_fields
            or not isinstance(step.get("id"), str)
            or step["id"] not in _PUBLIC_STEP_IDS
            or not isinstance(step.get("feature"), str)
            or step["feature"] not in _PUBLIC_FEATURES
            or not isinstance(step.get("action"), str)
            or step["action"] not in _PUBLIC_ACTIONS
            or not isinstance(step.get("eligibility"), str)
            or step["eligibility"]
            not in {
                "eligible",
                "blocked",
                "not_applicable",
                "pending_authorization",
                "review_required",
            }
            or not isinstance(step.get("physical_presence"), str)
            or step["physical_presence"] not in {"present", "absent", "unknown"}
            or step.get("outcome") != "pending"
            or step.get("human_review") != "pending"
            or not isinstance(step.get("reasons"), list)
            or not all(
                isinstance(reason, str) and reason in _SAFE_REASONS
                for reason in step["reasons"]
            )
        ):
            return False

        exclusion = step.get("action") == "exclude"
        if step.get("eligibility") == "review_required" or exclusion:
            if not (
                step.get("id") == "car_charger_reversal"
                and step.get("feature") == "car_charger"
                and step.get("physical_presence") == "unknown"
                and step.get("eligibility") == "review_required"
                and exclusion
                and step.get("safe_disable_proof")
                == {"runtime_option_enabled": False, "normal_control_available": False}
                and _EXCLUSION_REASON in step["reasons"]
            ):
                return False
        elif "safe_disable_proof" in step:
            return False

        inventory_status = step.get("inventory_preflight")
        feature = step.get("feature")
        if inventory_present and inventory_status is None and feature != "output":
            return False
        if inventory_status is not None and (
            not isinstance(inventory_status, str)
            or inventory_status
            not in {
                "operator_inspected_present",
                "not_required",
                "unknown",
            }
        ):
            return False
        if inventory_status == "operator_inspected_present":
            if (
                not inventory_present
                or feature not in _INVENTORY_FEATURES
                or feature not in inventory_features
                or step.get("physical_presence") != "unknown"
                or _INVENTORY_REASON not in step["reasons"]
            ):
                return False
            projected_inventory_features.add(feature)
        elif inventory_present and feature in inventory_features:
            return False
        if (
            _INVENTORY_REASON in step["reasons"]
            and inventory_status != "operator_inspected_present"
        ):
            return False
        if "inventory_preflight" in step and (
            not inventory_present or inventory_status is None
        ):
            return False

    return not inventory_present or projected_inventory_features == inventory_features
