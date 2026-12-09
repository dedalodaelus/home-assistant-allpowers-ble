"""Strict public scenario observation validator."""

from __future__ import annotations

import math
import re
from typing import Any

from ...discovery import safe_model, safe_version


_ALLOWED = {
    "pre_state",
    "post_state",
    "cleanup_post_state",
    "physical_outcome",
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
    "measured_seconds",
    "maximum_gap_seconds",
    "route",
    "station_model",
    "station_hardware_revision",
    "station_firmware_revision",
    "operator_mode",
    "operator_action",
    "target",
    "expected",
    "actual",
    "observation",
    "limitation_reason",
    "operator_app_result",
    "ha_observation",
}
_STATE_VALUES = {
    "on",
    "off",
    "yes",
    "no",
    "unable_to_observe",
    "two_hours",
    "standard",
    "mute",
    "performance",
    "sleep",
    "auto",
    "unknown",
    "unavailable",
    "could_not_connect",
    "connected",
    "unable_or_unwilling",
    "ha_stable",
    "ha_recovered",
}
_ENVELOPE_FIELDS = {"target", "expected", "actual", "observation", "limitation_reason"}
_BOOLEAN_FIELDS = {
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
}
_COUNT_FIELDS = {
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
}


def _valid_observation_keys(value: dict[str, Any], nested: bool) -> bool:
    allowed = _ALLOWED - _ENVELOPE_FIELDS if nested else _ALLOWED
    return not set(value) - allowed


def _valid_observation_envelope(value: dict[str, Any], nested: bool) -> bool:
    if (
        "target" in value
        and value["target"] is not None
        and (
            not isinstance(value["target"], str)
            or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value["target"]) is None
        )
    ):
        return False
    if (
        "expected" in value
        and value["expected"] is not None
        and (
            not isinstance(value["expected"], str)
            or re.fullmatch(r"[a-z][a-z0-9_ -]{0,127}", value["expected"]) is None
        )
    ):
        return False
    if "actual" in value and value["actual"] not in _STATE_VALUES | {
        None,
        "reconnected",
        "observation_incomplete",
        "completed",
        "inconclusive",
    }:
        return False
    if "limitation_reason" in value and value["limitation_reason"] not in {
        None,
        "restart_discontinuity",
        "operator_interruption_or_decline",
        "storage_limit",
        "trace_unavailable",
        "observation_unavailable",
        "precondition_or_observation_incomplete",
    }:
        return False
    return not (
        "observation" in value
        and not _valid_public_observation(value["observation"], nested=True)
    )


def _valid_state_fields(value: dict[str, Any]) -> bool:
    return all(
        value[key] in _STATE_VALUES
        for key in {"pre_state", "post_state", "cleanup_post_state"} & set(value)
    )


def _valid_boolean_fields(value: dict[str, Any]) -> bool:
    return all(type(value[key]) is bool for key in _BOOLEAN_FIELDS & set(value))


def _valid_numeric_fields(value: dict[str, Any]) -> bool:
    if not all(
        type(value[key]) is int and 0 <= value[key] <= 1_000_000
        for key in _COUNT_FIELDS & set(value)
    ):
        return False
    return all(
        type(value[key]) in (int, float)
        and math.isfinite(value[key])
        and 0 <= value[key] <= 86_400
        for key in {"measured_seconds", "maximum_gap_seconds"} & set(value)
    )


def _valid_route_and_device(value: dict[str, Any]) -> bool:
    if "route" in value and value["route"] not in {
        "local_adapter",
        "active_proxy",
        "unverified",
        "mixed",
    }:
        return False
    if (
        "station_model" in value
        and safe_model(value["station_model"]) != value["station_model"]
    ):
        return False
    for key in {"station_hardware_revision", "station_firmware_revision"} & set(value):
        if safe_version(value[key]) != value[key]:
            return False
    return True


def _valid_operator_fields(value: dict[str, Any]) -> bool:
    if "operator_mode" in value and value["operator_mode"] not in {
        "interactive",
        "non_interactive",
    }:
        return False
    allowed_actions = {
        "route interruption and restoration",
        "vendor-app contention",
        "Home Assistant or integration reload/upgrade",
    }
    if "operator_action" in value and value["operator_action"] not in allowed_actions:
        return False
    if "operator_app_result" in value and value["operator_app_result"] not in {
        "could_not_connect",
        "connected",
        "unable_or_unwilling",
    }:
        return False
    return "ha_observation" not in value or value["ha_observation"] in {
        "ha_stable",
        "ha_recovered",
        "inconclusive",
    }


def _valid_public_observation(value: Any, *, nested: bool = False) -> bool:
    if not isinstance(value, dict):
        return False
    return all(
        (
            _valid_observation_keys(value, nested),
            _valid_observation_envelope(value, nested),
            _valid_state_fields(value),
            _valid_boolean_fields(value),
            _valid_numeric_fields(value),
            _valid_route_and_device(value),
            _valid_operator_fields(value),
        )
    )
