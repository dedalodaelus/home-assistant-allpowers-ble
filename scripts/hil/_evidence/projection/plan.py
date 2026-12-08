"""Project private guided plans through the public plan allowlist."""

from __future__ import annotations

from typing import Any

from ...discovery import safe_model, safe_version
from ..schema.plan_contract import (
    GUIDED_PLAN_REASONS,
    PHYSICAL_INVENTORY_FEATURES,
    PUBLIC_GUIDED_STEP_IDS,
)

_SAFE_DISABLE_PROOF = {
    "runtime_option_enabled": False,
    "normal_control_available": False,
}
_INVENTORY_REVIEW_REASON = (
    "operator physical-inventory preflight permits acquisition only; "
    "independent review is still required"
)
_EXCLUSION_REVIEW_REASON = (
    "optional control is disabled by policy and its normal HA control is "
    "unavailable; explicit review is required"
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
}


def _project_inventory(
    value: dict[str, Any],
) -> tuple[bool, dict[str, dict[str, str]]] | None:
    if "physical_inventory_preflight" not in value:
        return False, {}
    inventory = value.get("physical_inventory_preflight")
    if (
        not isinstance(inventory, dict)
        or set(inventory) != {"source", "features"}
        or inventory.get("source") != "operator_physical_inspection"
        or not isinstance(inventory.get("features"), dict)
        or set(inventory["features"]) - PHYSICAL_INVENTORY_FEATURES
    ):
        return None
    features: dict[str, dict[str, str]] = {}
    for feature, inspection in inventory["features"].items():
        if (
            not isinstance(inspection, dict)
            or set(inspection) != {"outcome", "basis"}
            or inspection.get("outcome") != "present"
            or inspection.get("basis") != "operator_physical_inspection"
        ):
            return None
        features[feature] = {
            "outcome": "present",
            "basis": "operator_physical_inspection",
        }
    return True, features


def _valid_exclusion_review(step: dict[str, Any]) -> bool:
    return (
        step.get("id") == "car_charger_reversal"
        and step.get("feature") == "car_charger"
        and step.get("physical_presence") == "unknown"
        and step.get("eligibility") == "review_required"
        and step.get("action") == "exclude"
        and step.get("safe_disable_proof") == _SAFE_DISABLE_PROOF
        and _EXCLUSION_REVIEW_REASON in step.get("reasons", [])
    )


def _valid_inventory_step(
    step: dict[str, Any],
    inventory_present: bool,
    inventory_features: dict[str, dict[str, str]],
) -> tuple[bool, str | None]:
    status = step.get("inventory_preflight")
    feature = step.get("feature")
    if inventory_present and status is None and feature != "output":
        return False, None
    if (
        inventory_present
        and status is not None
        and status
        not in {
            "operator_inspected_present",
            "not_required",
            "unknown",
        }
    ):
        return False, None
    if status == "operator_inspected_present":
        if (
            not inventory_present
            or feature not in PHYSICAL_INVENTORY_FEATURES
            or feature not in inventory_features
            or step.get("physical_presence") != "unknown"
            or _INVENTORY_REVIEW_REASON not in step["reasons"]
        ):
            return False, None
        return True, feature
    if inventory_present and feature in inventory_features:
        return False, None
    if _INVENTORY_REVIEW_REASON in step["reasons"]:
        return False, None
    return True, None


def _valid_plan_step_shape(step: dict[str, Any]) -> bool:
    return (
        isinstance(step.get("id"), str)
        and step["id"] in PUBLIC_GUIDED_STEP_IDS
        and step.get("eligibility")
        in {
            "eligible",
            "blocked",
            "not_applicable",
            "pending_authorization",
            "review_required",
        }
        and step.get("outcome") == "pending"
        and step.get("human_review") == "pending"
        and isinstance(step.get("reasons"), list)
        and all(
            isinstance(reason, str) and reason in GUIDED_PLAN_REASONS
            for reason in step["reasons"]
        )
    )


def _valid_plan_step(
    step: dict[str, Any],
    inventory_present: bool,
    inventory_features: dict[str, dict[str, str]],
) -> tuple[bool, str | None]:
    if not _valid_plan_step_shape(step):
        return False, None
    exclusion_step = step.get("action") == "exclude"
    if (step.get("eligibility") == "review_required" or exclusion_step) and not (
        _valid_exclusion_review(step)
    ):
        return False, None
    return _valid_inventory_step(step, inventory_present, inventory_features)


def _project_plan_step(step: dict[str, Any], inventory_present: bool) -> dict[str, Any]:
    feature = step.get("feature")
    inventory_status = step.get("inventory_preflight")
    projected = {
        "id": step["id"],
        "feature": feature if feature in _PUBLIC_FEATURES else "unknown",
        "eligibility": step["eligibility"],
        "action": step.get("action")
        if step.get("action")
        in {"read_only", "manual", "write", "not_applicable", "exclude"}
        else "unknown",
        "physical_presence": step.get("physical_presence")
        if step.get("physical_presence") in {"present", "absent", "unknown"}
        else "unknown",
        "outcome": step["outcome"],
        "reasons": step["reasons"],
        "human_review": step["human_review"],
    }
    if (
        step.get("id") == "car_charger_reversal"
        and step.get("action") == "exclude"
        and step.get("safe_disable_proof") == _SAFE_DISABLE_PROOF
    ):
        projected["safe_disable_proof"] = dict(_SAFE_DISABLE_PROOF)
    if inventory_present and inventory_status is not None:
        projected["inventory_preflight"] = inventory_status
    return projected


def _public_tier_plan(value: dict[str, Any]) -> dict[str, Any] | None:
    """Project guided plans through a narrow public evidence allowlist."""
    if (
        value.get("schema_version") != 1
        or value.get("requested_tier") not in {"bronze", "silver", "gold"}
        or value.get("execution_tier", value.get("requested_tier"))
        not in {"bronze", "silver", "gold"}
        or value.get("attained_tier") is not None
        or value.get("review_state") != "pending"
        or not isinstance(value.get("steps"), list)
        or len(value["steps"]) > 32
        or type(value.get("operator_actions_estimate")) is not int
        or not 0 <= value["operator_actions_estimate"] <= 128
    ):
        return None
    device = value.get("device")
    if not isinstance(device, dict):
        return None
    inventory = _project_inventory(value)
    if inventory is None:
        return None
    inventory_present, inventory_features = inventory
    model = safe_model(device.get("model")) or "unknown"
    route = device.get("verified_route")
    if route not in {None, "local_adapter", "active_proxy"}:
        route = None
    steps = []
    projected_inventory_features: set[str] = set()
    for step in value["steps"]:
        if not isinstance(step, dict):
            return None
        valid, inspected_feature = _valid_plan_step(
            step, inventory_present, inventory_features
        )
        if not valid:
            return None
        if inspected_feature is not None:
            projected_inventory_features.add(inspected_feature)
        steps.append(_project_plan_step(step, inventory_present))
    if inventory_present and projected_inventory_features != set(inventory_features):
        return None
    projected = {
        "schema_version": 1,
        "requested_tier": value["requested_tier"],
        "attained_tier": None,
        "review_state": "pending",
        "device": {
            "model": model,
            "hardware_revision": safe_version(device.get("hardware_revision")),
            "firmware_revision": safe_version(device.get("firmware_revision")),
            "verified_route": route,
        },
        "operator_actions_estimate": value["operator_actions_estimate"],
        "steps": steps,
    }
    if inventory_present:
        projected["physical_inventory_preflight"] = {
            "source": "operator_physical_inspection",
            "features": inventory_features,
        }
    execution_tier = value.get("execution_tier", value["requested_tier"])
    if execution_tier != value["requested_tier"]:
        projected["execution_tier"] = execution_tier
    return projected
