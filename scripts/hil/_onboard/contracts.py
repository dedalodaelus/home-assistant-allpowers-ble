"""Stable policy identifiers used by onboarding evidence checks."""

VERIFIED_ROUTES = {"local_adapter", "active_proxy"}
PASS_OUTCOMES = {"pass", "not_applicable"}
BRONZE_REQUIRED_STEP_CONTRACTS = {
    "read_only_probe": {
        "feature": "telemetry",
        "action": "read_only",
        "required_evidence": ["fresh telemetry", "physical plausibility"],
    },
    "physical_plausibility_observation": {
        "feature": "telemetry",
        "action": "manual",
        "required_evidence": [
            "separate operator observation",
            "fresh telemetry context",
        ],
    },
}

TIER_REQUIRED_STEP_IDS = {
    "bronze": set(BRONZE_REQUIRED_STEP_CONTRACTS),
    "silver": {
        *BRONZE_REQUIRED_STEP_CONTRACTS,
        "ac_output_cycle",
        "dc_output_cycle",
        "light_output_cycle",
        "basic_reconnect",
        "minimum_output_requirement",
    },
    "gold": {
        *BRONZE_REQUIRED_STEP_CONTRACTS,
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
    },
}

TIER_OPTIONAL_ABSENCE_FEATURES = {
    "ac_output_cycle": "ac_output",
    "dc_output_cycle": "dc_output",
    "light_output_cycle": "light_output",
    "eco_mode_reversal": "eco_mode",
    "work_mode_reversal": "work_mode",
    "eco_timeout_reversal": "eco_timeout",
    "car_charger_reversal": "car_charger",
}
