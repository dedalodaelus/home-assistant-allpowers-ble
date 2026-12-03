"""Project private guided plans through the public plan allowlist."""

from __future__ import annotations

from typing import Any

from ...discovery import safe_model, safe_version


def _public_tier_plan(value: dict[str, Any]) -> dict[str, Any] | None:
    """Project guided plans through a narrow public evidence allowlist."""
    safe_reasons = {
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
    safe_step_ids = {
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
    inventory_present = "physical_inventory_preflight" in value
    inventory_features: dict[str, dict[str, str]] = {}
    inventory_feature_names = {
        "ac_output",
        "dc_output",
        "light_output",
        "eco_mode",
        "work_mode",
        "eco_timeout",
        "car_charger",
    }
    if inventory_present:
        inventory = value.get("physical_inventory_preflight")
        if (
            not isinstance(inventory, dict)
            or set(inventory) != {"source", "features"}
            or inventory.get("source") != "operator_physical_inspection"
            or not isinstance(inventory.get("features"), dict)
            or set(inventory["features"]) - inventory_feature_names
        ):
            return None
        for feature, inspection in inventory["features"].items():
            if (
                not isinstance(inspection, dict)
                or set(inspection) != {"outcome", "basis"}
                or inspection.get("outcome") != "present"
                or inspection.get("basis") != "operator_physical_inspection"
            ):
                return None
            inventory_features[feature] = {
                "outcome": "present",
                "basis": "operator_physical_inspection",
            }
    model = safe_model(device.get("model")) or "unknown"
    route = device.get("verified_route")
    if route not in {None, "local_adapter", "active_proxy"}:
        route = None
    steps = []
    projected_inventory_features: set[str] = set()
    for step in value["steps"]:
        if not isinstance(step, dict):
            return None
        if (
            not isinstance(step.get("id"), str)
            or step["id"] not in safe_step_ids
            or step.get("eligibility")
            not in {
                "eligible",
                "blocked",
                "not_applicable",
                "pending_authorization",
                "review_required",
            }
            or step.get("outcome") != "pending"
            or step.get("human_review") != "pending"
            or not isinstance(step.get("reasons"), list)
            or not all(
                isinstance(reason, str) and reason in safe_reasons
                for reason in step["reasons"]
            )
        ):
            return None
        inventory_status = step.get("inventory_preflight")
        feature = step.get("feature")
        exclusion_step = step.get("action") == "exclude"
        if step.get("eligibility") == "review_required" or exclusion_step:
            if not (
                step.get("id") == "car_charger_reversal"
                and feature == "car_charger"
                and step.get("physical_presence") == "unknown"
                and step.get("eligibility") == "review_required"
                and exclusion_step
                and step.get("safe_disable_proof")
                == {
                    "runtime_option_enabled": False,
                    "normal_control_available": False,
                }
                and "optional control is disabled by policy and its normal HA control is unavailable; explicit review is required"
                in step.get("reasons", [])
            ):
                return None
        if inventory_present and inventory_status is None and feature != "output":
            return None
        if (
            inventory_present
            and inventory_status is not None
            and inventory_status
            not in {
                "operator_inspected_present",
                "not_required",
                "unknown",
            }
        ):
            return None
        if inventory_status == "operator_inspected_present":
            if (
                not inventory_present
                or feature not in inventory_feature_names
                or feature not in inventory_features
                or step.get("physical_presence") != "unknown"
                or "operator physical-inventory preflight permits acquisition only; independent review is still required"
                not in step["reasons"]
            ):
                return None
            projected_inventory_features.add(feature)
        elif inventory_present and feature in inventory_features:
            return None
        if (
            "operator physical-inventory preflight permits acquisition only; independent review is still required"
            in step["reasons"]
            and inventory_status != "operator_inspected_present"
        ):
            return None
        steps.append(
            {
                "id": step["id"],
                "feature": feature
                if feature
                in {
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
                else "unknown",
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
                **(
                    {
                        "safe_disable_proof": {
                            "runtime_option_enabled": False,
                            "normal_control_available": False,
                        }
                    }
                    if step.get("id") == "car_charger_reversal"
                    and step.get("action") == "exclude"
                    and step.get("safe_disable_proof")
                    == {
                        "runtime_option_enabled": False,
                        "normal_control_available": False,
                    }
                    else {}
                ),
                **(
                    {"inventory_preflight": inventory_status}
                    if inventory_present and inventory_status is not None
                    else {}
                ),
            }
        )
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
