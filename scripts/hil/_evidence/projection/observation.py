"""Project declaration-backed public scenario observations."""

from __future__ import annotations

import math
import re
from typing import Any

from ...discovery import safe_model, safe_version
from ..schema.common import DECLARATION_BY_ID


def _public_observation(scenario_id: str, step: dict[str, Any]) -> dict[str, Any]:
    """Project only typed values and declaration-backed expectations."""
    declaration = DECLARATION_BY_ID.get(scenario_id)
    step_id = step.get("step_id")
    declared_step_id = step_id
    if step_id == "soak_segment":
        if scenario_id == "soak_24h_observation":
            declared_step_id = "periodic_observation"
        elif scenario_id == "short_stability_observation":
            declared_step_id = "short_observation"
    declared_step = (
        next(
            (item for item in declaration.steps if item.get("id") == declared_step_id),
            None,
        )
        if declaration is not None
        else None
    )
    allowed_values = {
        "on",
        "off",
        "two_hours",
        "standard",
        "mute",
        "performance",
        "sleep",
        "auto",
        "unknown",
        "unavailable",
        "could_not_connect",
        "unable_or_unwilling",
        "yes",
        "route interruption and restoration",
        "connected",
        "ha_stable",
        "ha_recovered",
        "inconclusive",
    }
    if declared_step is not None and isinstance(declared_step.get("expected"), str):
        declared_expected = declared_step["expected"]
        if re.fullmatch(r"[a-z][a-z0-9_ -]{0,80}", declared_expected):
            allowed_values.add(declared_expected)

    def state_value(name: str) -> str | None:
        value = step.get(name)
        return value if isinstance(value, str) and value in allowed_values else None

    observation: dict[str, Any] = {}
    for name in (
        "pre_state",
        "post_state",
        "cleanup_post_state",
        "physical_outcome",
        "operator_action",
    ):
        value = state_value(name)
        if value is not None:
            observation[name] = value
    for name in (
        "connected",
        "status_fresh",
        "disconnect_observed",
        "operator_confirmed",
        "restoration_confirmed",
        "observed_connected",
        "route_verified",
        "trace_complete",
        "fresh_status_telemetry",
        "status_notification_marker_available",
        "restart_discontinuity",
        "data_limit_hit",
    ):
        if type(step.get(name)) is bool:
            observation[name] = step[name]
    for name in (
        "session_generation",
        "session_generation_before",
        "session_generation_after",
        "segment",
        "sample_count",
        "trace_count",
        "dropped_traces",
        "clock_discontinuities",
        "fresh_status_sample_count",
        "status_notifications_observed",
    ):
        value = step.get(name)
        if type(value) is int and 0 <= value <= 1_000_000:
            observation[name] = value
    for name in ("measured_seconds", "maximum_gap_seconds"):
        value = step.get(name)
        if (type(value) is int or type(value) is float) and math.isfinite(value):
            if not 0 <= value <= 86_400:
                continue
            observation[name] = value
    route = step.get("route")
    if route in {"local_adapter", "active_proxy", "unverified", "mixed"}:
        observation["route"] = route
    for source, target_key in (
        ("station_model", "station_model"),
        ("station_hardware_revision", "station_hardware_revision"),
        ("station_firmware_revision", "station_firmware_revision"),
    ):
        value = step.get(source)
        safe: str | None
        if source == "station_model":
            safe = safe_model(value)
        else:
            safe = safe_version(value)
        if safe is not None:
            observation[target_key] = safe
    operator_mode = step.get("operator_mode")
    if operator_mode in {"interactive", "non_interactive"}:
        observation["operator_mode"] = operator_mode
    action = step.get("action")
    if action in {
        "route interruption and restoration",
        "vendor-app contention",
        "Home Assistant or integration reload/upgrade",
    }:
        observation["operator_action"] = action
    app_result = state_value("operator_app_result")
    if app_result is not None:
        observation["operator_app_result"] = app_result
    ha_observation = state_value("ha_observation")
    if ha_observation is not None:
        observation["ha_observation"] = ha_observation

    target: str | None = (
        declared_step.get("target") if declared_step is not None else None
    )
    expected: str | None = (
        declared_step.get("expected") if declared_step is not None else None
    )
    executed_pre_state = step.get("pre_state")
    if executed_pre_state is None and isinstance(step.get("observation"), dict):
        executed_pre_state = step["observation"].get("pre_state")
    if (
        scenario_id == "settings_eco_mode"
        and step_id == "eco_mode_on"
        and expected == "on"
        and step.get("expected") == "off"
        and executed_pre_state == "on"
    ):
        # The only alternate ECO action is the declared, reversible off edge
        # when the original value was already on. Never publish arbitrary
        # private requested values as public expectations.
        expected = "off"
    if not isinstance(target, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", target):
        target = None
    if not isinstance(expected, str) or not 0 < len(expected) <= 128:
        expected = None
    actual = state_value("post_state")
    if actual is None and step.get("step_id") == "recovered_session":
        if (
            step.get("connected") is True
            and type(step.get("session_generation_after")) is int
        ):
            actual = state_value("ha_observation") or "reconnected"
        elif step.get("trace_complete") is False:
            actual = "observation_incomplete"
    if actual is None and step.get("step_id") == "soak_segment":
        outcome = step.get("outcome")
        if scenario_id == "soak_24h_observation":
            actual = "completed" if outcome == "pass" else "inconclusive"
        else:
            actual = outcome if outcome in {"pass", "fail"} else "inconclusive"
    reason = step.get("reason")
    limitation = None
    if isinstance(reason, str) and not (
        scenario_id == "short_stability_observation"
        and step.get("outcome") in {"pass", "fail"}
    ):
        lowered = reason.lower()
        if "restart" in lowered or "unobserved interval" in lowered:
            limitation = "restart_discontinuity"
        elif "interrupt" in lowered or "declined" in lowered or "confirm" in lowered:
            limitation = "operator_interruption_or_decline"
        elif "storage" in lowered or "byte cap" in lowered:
            limitation = "storage_limit"
        elif "trace" in lowered or "capture" in lowered:
            limitation = "trace_unavailable"
        elif "fresh" in lowered or "status" in lowered or "telemetry" in lowered:
            limitation = "observation_unavailable"
        else:
            limitation = "precondition_or_observation_incomplete"
    return {
        "target": target,
        "expected": expected,
        "actual": actual,
        "observation": observation,
        "limitation_reason": limitation,
    }
