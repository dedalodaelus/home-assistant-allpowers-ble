"""Strict public scenario observation validator."""

from __future__ import annotations

import math
import re
from typing import Any

from ...discovery import safe_model, safe_version


def _valid_public_observation(value: Any, *, nested: bool = False) -> bool:
    if not isinstance(value, dict):
        return False
    allowed = {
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
    state_values = {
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
    envelope_fields = {
        "target",
        "expected",
        "actual",
        "observation",
        "limitation_reason",
    }
    if set(value) - (allowed - envelope_fields if nested else allowed):
        return False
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
    if "actual" in value and value["actual"] not in state_values | {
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
    if "observation" in value and not _valid_public_observation(
        value["observation"], nested=True
    ):
        return False
    for key in {"pre_state", "post_state", "cleanup_post_state"} & set(value):
        if value[key] not in state_values:
            return False
    for key in {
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
    } & set(value):
        if type(value[key]) is not bool:
            return False
    for key in {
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
    } & set(value):
        if type(value[key]) is not int or not 0 <= value[key] <= 1_000_000:
            return False
    for key in {"measured_seconds", "maximum_gap_seconds"} & set(value):
        if (
            type(value[key]) not in (int, float)
            or not math.isfinite(value[key])
            or not 0 <= value[key] <= 86_400
        ):
            return False
    if "route" in value and value["route"] not in {
        "local_adapter",
        "active_proxy",
        "unverified",
        "mixed",
    }:
        return False
    for key in {"route_verified", "trace_complete"} & set(value):
        if type(value[key]) is not bool:
            return False
    if (
        "station_model" in value
        and safe_model(value["station_model"]) != value["station_model"]
    ):
        return False
    for key in {"station_hardware_revision", "station_firmware_revision"} & set(value):
        if safe_version(value[key]) != value[key]:
            return False
    if "operator_mode" in value and value["operator_mode"] not in {
        "interactive",
        "non_interactive",
    }:
        return False
    if "operator_action" in value and value["operator_action"] not in {
        "route interruption and restoration",
        "vendor-app contention",
        "Home Assistant or integration reload/upgrade",
    }:
        return False
    if "operator_app_result" in value and value["operator_app_result"] not in {
        "could_not_connect",
        "connected",
        "unable_or_unwilling",
    }:
        return False
    if "ha_observation" in value and value["ha_observation"] not in {
        "ha_stable",
        "ha_recovered",
        "inconclusive",
    }:
        return False
    return True
