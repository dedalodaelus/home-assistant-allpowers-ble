"""Validation for optional HIL capability snapshot fields."""

from __future__ import annotations

import math
from typing import Any

from .types import HAAPIError


def normalize_hil_optional_fields(
    result: dict[str, Any],
    normalized: dict[str, Any],
    capabilities: dict[str, Any],
) -> dict[str, Any]:
    output_states = result.get("output_states")
    if output_states is not None:
        output_state_keys = {"ac_output", "dc_output", "light_output"}
        if (
            not isinstance(output_states, dict)
            or set(output_states) != output_state_keys
            or any(
                value is not None and type(value) is not bool
                for value in output_states.values()
            )
        ):
            raise HAAPIError("Malformed HIL output state snapshot")
        normalized["output_states"] = dict(output_states)
    else:
        normalized["output_states"] = None
    settings_options = result.get("settings_options")
    if settings_options is not None:
        if (
            not isinstance(settings_options, dict)
            or type(settings_options.get("keepalive_enabled")) is not bool
            or any(
                type(settings_options.get(key)) not in {int, float}
                or not math.isfinite(settings_options[key])
                or settings_options[key] <= 0
                for key in (
                    "keepalive_interval_seconds",
                    "stale_timeout_seconds",
                )
            )
        ):
            raise HAAPIError("Malformed HIL settings option snapshot")
        normalized["settings_options"] = dict(settings_options)
    else:
        normalized["settings_options"] = None
    normalized["capabilities"] = dict(capabilities)
    if result["schema_version"] == 2:
        features = result.get("features")
        allowed_features = {
            "ac_output",
            "dc_output",
            "light_output",
            "eco_mode",
            "work_mode",
            "eco_timeout",
            "car_charger",
            "telemetry",
        }
        if not isinstance(features, dict) or set(features) != allowed_features:
            raise HAAPIError("Malformed HIL feature snapshot")
        normalized_features = {}
        for name, facts in features.items():
            if (
                not isinstance(facts, dict)
                or set(facts)
                != {
                    "physical_presence",
                    "production_authorized",
                    "candidate_hil_eligible",
                    "runtime_ready",
                }
                or facts["physical_presence"] not in {"present", "absent", "unknown"}
                or any(
                    type(facts[key]) is not bool
                    for key in (
                        "production_authorized",
                        "candidate_hil_eligible",
                        "runtime_ready",
                    )
                )
            ):
                raise HAAPIError("Malformed HIL feature facts")
            normalized_features[name] = dict(facts)
        normalized["features"] = normalized_features
    return normalized
