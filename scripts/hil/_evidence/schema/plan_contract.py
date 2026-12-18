"""Shared immutable vocabulary for guided-plan projection and validation."""

from ...tier_contract import PHYSICAL_INVENTORY_FEATURES, PUBLIC_GUIDED_STEP_IDS

__all__ = [
    "GUIDED_PLAN_REASONS",
    "PHYSICAL_INVENTORY_FEATURES",
    "PUBLIC_GUIDED_STEP_IDS",
]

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
