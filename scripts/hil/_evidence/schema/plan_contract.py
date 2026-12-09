"""Shared immutable vocabulary for guided-plan projection and validation."""

PUBLIC_GUIDED_STEP_IDS = frozenset(
    {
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
)

GUIDED_PLAN_REASONS = frozenset(
    {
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
)

PHYSICAL_INVENTORY_FEATURES = frozenset(
    {
        "ac_output",
        "dc_output",
        "light_output",
        "eco_mode",
        "work_mode",
        "eco_timeout",
        "car_charger",
    }
)
