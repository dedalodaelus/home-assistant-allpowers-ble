"""Complete synthetic guided plans with the steps a real plan always declares."""

from __future__ import annotations

from typing import Any

# Literal oracle, intentionally independent of scripts.hil.tier_contract.
_BRONZE = {
    "read_only_probe": "telemetry",
    "physical_plausibility_observation": "telemetry",
}
_SILVER = {
    **_BRONZE,
    "ac_output_cycle": "ac_output",
    "dc_output_cycle": "dc_output",
    "light_output_cycle": "light_output",
    "basic_reconnect": "telemetry",
    "minimum_output_requirement": "output",
}
_GOLD = {
    **_SILVER,
    "eco_mode_reversal": "eco_mode",
    "work_mode_reversal": "work_mode",
    "eco_timeout_reversal": "eco_timeout",
    "car_charger_reversal": "car_charger",
    "guarded_recovery": "telemetry",
}
TIER_STEP_FEATURES = {"bronze": _BRONZE, "silver": _SILVER, "gold": _GOLD}


def complete_plan_steps(plan: dict[str, Any]) -> dict[str, Any]:
    """Append neutral blocked steps for every tier step a test plan omits.

    The steps a test is about keep their position and content; only the
    remaining declarations of the plan's effective tier are added.
    """
    tier = plan.get("execution_tier", plan["requested_tier"])
    present = {step["id"] for step in plan["steps"]}
    plan["steps"] = [
        *plan["steps"],
        *(
            {
                "id": step_id,
                "feature": feature,
                "eligibility": "blocked",
                "physical_presence": "unknown",
                "outcome": "pending",
                "reasons": ["physical presence is unknown or unreviewed"],
                "human_review": "pending",
            }
            for step_id, feature in TIER_STEP_FEATURES[tier].items()
            if step_id not in present
        ),
    ]
    return plan
