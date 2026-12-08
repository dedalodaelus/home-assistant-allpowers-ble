"""Validate public environment, session, and scenario member schemas."""

from __future__ import annotations

import math
import re
from typing import Any

from ...api import HAAPIError
from ...discovery import KNOWN_MODELS
from ..contract_proofs import _safe_utc
from ..schema.common import (
    BINARY_KEYS,
    OUTCOMES,
    PREFLIGHT_CHECKS,
    PREFLIGHT_RESULTS,
    REQUESTED_ROUTES,
    RUNTIME_CAPABILITIES,
    SCENARIO_IDS,
    SENSOR_KEYS,
    STEP_IDS,
    _is_public_model,
    _is_public_read_only_value,
    _is_public_version,
    _valid_public_facts,
)
from ..schema.observations import _valid_public_observation
from ..schema.plan import _valid_public_tier_plan


_ENVIRONMENT_FIELDS = {"home_assistant", "runner_host", "integration"}
_SESSION_FIELDS = {
    "run_id",
    "scenario_id",
    "qualification_status",
    "mode",
    "route",
    "preflight",
    "telemetry",
    "runtime_capabilities",
    "controls",
    "test_plan",
    "started_at",
    "device",
}
_RUNTIME_FIELDS = {
    "available",
    "connected",
    "status_fresh",
    "settings_fresh",
    "pending_transaction",
    "capabilities",
}
_EXTENDED_RUNTIME_FIELDS = _RUNTIME_FIELDS | {
    "schema_version",
    "verified",
    "identity_conflicted",
    "session_generation",
    "features",
}
_IDENTITY_RUNTIME_FIELDS = _EXTENDED_RUNTIME_FIELDS | {
    "model",
    "hardware_revision",
    "firmware_revision",
}
_OPTIONAL_RUNTIME_BOOLEANS = {
    "connected",
    "status_fresh",
    "settings_fresh",
    "pending_transaction",
}


def _validate_public_route(route: Any) -> None:
    observed = route.get("observed") if isinstance(route, dict) else None
    if (
        not isinstance(route, dict)
        or not route
        or set(route) - {"observed", "requested"}
        or (
            "requested" in route
            and (
                not isinstance(route["requested"], str)
                or route["requested"] not in REQUESTED_ROUTES
            )
        )
        or (
            "observed" in route
            and (
                not isinstance(observed, dict)
                or set(observed) != {"value", "verified"}
                or not isinstance(observed.get("value"), str)
                or observed.get("value")
                not in {"local_adapter", "active_proxy", "unverified"}
                or type(observed.get("verified")) is not bool
            )
        )
    ):
        raise HAAPIError("Invalid public route metadata")


def _validate_public_preflight(preflight: Any) -> None:
    if (
        not isinstance(preflight, dict)
        or set(preflight) - {"overall", "checks"}
        or "overall" not in preflight
        or not isinstance(preflight.get("overall"), str)
        or preflight.get("overall") not in {"ready", "incomplete", "inconclusive"}
    ):
        raise HAAPIError("Invalid public preflight metadata")
    if "checks" not in preflight:
        return
    checks = preflight["checks"]
    if (
        not isinstance(checks, dict)
        or set(checks) - PREFLIGHT_CHECKS
        or any(
            not isinstance(status, str) or status not in PREFLIGHT_RESULTS
            for status in checks.values()
        )
    ):
        raise HAAPIError("Invalid public preflight metadata")


def _validate_public_telemetry(telemetry: Any) -> None:
    if not isinstance(telemetry, dict) or set(telemetry) - set(
        SENSOR_KEYS + BINARY_KEYS
    ):
        raise HAAPIError("Invalid public telemetry metadata")
    for key, fact in telemetry.items():
        if (
            not isinstance(fact, dict)
            or set(fact) != {"value", "verified"}
            or type(fact.get("verified")) is not bool
            or not _is_public_read_only_value(key, fact.get("value"))
            or fact["verified"] != (fact["value"] is not None)
        ):
            raise HAAPIError("Invalid public telemetry value")


def _validate_runtime_shape(runtime: Any) -> None:
    if not isinstance(runtime, dict) or set(runtime) not in (
        _RUNTIME_FIELDS,
        _EXTENDED_RUNTIME_FIELDS,
        _IDENTITY_RUNTIME_FIELDS,
    ):
        raise HAAPIError("Invalid public runtime capabilities")
    if type(runtime.get("available")) is not bool:
        raise HAAPIError("Invalid public runtime capabilities")
    if any(
        runtime.get(name) is not None and type(runtime[name]) is not bool
        for name in _OPTIONAL_RUNTIME_BOOLEANS
    ):
        raise HAAPIError("Invalid public runtime capabilities")
    capabilities = runtime.get("capabilities")
    if (
        not isinstance(capabilities, dict)
        or set(capabilities) - RUNTIME_CAPABILITIES
        or any(type(flag) is not bool for flag in capabilities.values())
    ):
        raise HAAPIError("Invalid public runtime capabilities")
    if not runtime["available"] and (
        capabilities
        or any(runtime[name] is not None for name in _OPTIONAL_RUNTIME_BOOLEANS)
    ):
        raise HAAPIError("Invalid public runtime capabilities")


def _validate_extended_runtime(runtime: dict[str, Any]) -> None:
    if set(runtime) not in (_EXTENDED_RUNTIME_FIELDS, _IDENTITY_RUNTIME_FIELDS):
        return
    features = runtime.get("features")
    charger = features.get("car_charger") if isinstance(features, dict) else None
    if (
        runtime.get("schema_version") != 2
        or runtime.get("available") is not True
        or runtime.get("verified") is not True
        or type(runtime.get("identity_conflicted")) is not bool
        or type(runtime.get("session_generation")) is not int
        or runtime["session_generation"] < 1
        or not isinstance(features, dict)
        or set(features) != {"car_charger"}
        or not isinstance(charger, dict)
        or set(charger) != {"physical_presence", "runtime_ready"}
        or charger.get("physical_presence") not in {"present", "absent", "unknown"}
        or type(charger.get("runtime_ready")) is not bool
    ):
        raise HAAPIError("Invalid public runtime capabilities")


def _validate_runtime_identity(runtime: dict[str, Any]) -> None:
    if set(runtime) != _IDENTITY_RUNTIME_FIELDS:
        return
    if (
        not _is_public_model(runtime.get("model"))
        or runtime.get("model") not in KNOWN_MODELS
        or not _is_public_version(runtime.get("hardware_revision"))
        or not _is_public_version(runtime.get("firmware_revision"))
    ):
        raise HAAPIError("Invalid public runtime capabilities")


def _validate_public_runtime(runtime: Any) -> None:
    _validate_runtime_shape(runtime)
    _validate_extended_runtime(runtime)
    _validate_runtime_identity(runtime)


def _validate_public_controls(controls: Any) -> None:
    if (
        not isinstance(controls, dict)
        or set(controls) != {"car_charger"}
        or not isinstance(controls["car_charger"], dict)
        or set(controls["car_charger"])
        not in ({"available"}, {"available", "availability_verified"})
        or type(controls["car_charger"].get("available")) is not bool
        or (
            "availability_verified" in controls["car_charger"]
            and type(controls["car_charger"]["availability_verified"]) is not bool
        )
    ):
        raise HAAPIError("Invalid public control availability")


def _validate_public_device(device: Any) -> None:
    if not isinstance(device, dict):
        raise HAAPIError("Invalid public device metadata")
    if set(device) - {"model", "hardware_version", "firmware_version"}:
        raise HAAPIError("Unexpected public device metadata")
    for key, fact in device.items():
        valid_record = (
            isinstance(fact, dict)
            and set(fact) == {"value", "source", "verified"}
            and fact.get("source") == "ha_device_registry"
            and type(fact.get("verified")) is bool
        )
        if key == "model":
            valid_value = (
                isinstance(fact, dict)
                and isinstance(fact.get("value"), str)
                and _is_public_model(fact["value"])
            )
        else:
            valid_value = isinstance(fact, dict) and _is_public_version(
                fact.get("value")
            )
        if not valid_record or not valid_value:
            raise HAAPIError("Unsafe public device values")


def _validate_device_runtime_scope(
    public_session: dict[str, Any], device: dict[str, Any]
) -> None:
    runtime = public_session.get("runtime_capabilities", {})
    identity = {"model", "hardware_revision", "firmware_revision"}
    if not isinstance(runtime, dict) or not identity <= set(runtime):
        return
    plan = public_session.get("test_plan", {})
    plan_device = plan.get("device") if isinstance(plan, dict) else None
    scope_matches = (
        isinstance(plan_device, dict)
        and device.get("model", {}).get("verified") is True
        and device.get("hardware_version", {}).get("verified") is True
        and device.get("firmware_version", {}).get("verified") is True
        and plan_device.get("model") == runtime.get("model")
        and plan_device.get("hardware_revision") == runtime.get("hardware_revision")
        and plan_device.get("firmware_revision") == runtime.get("firmware_revision")
        and device.get("model", {}).get("value") == runtime.get("model")
        and device.get("hardware_version", {}).get("value")
        == runtime.get("hardware_revision")
        and device.get("firmware_version", {}).get("value")
        == runtime.get("firmware_revision")
    )
    if not scope_matches:
        raise HAAPIError("Public runtime identity does not match the run scope")


def _validate_session_fields(public_session: dict[str, Any]) -> None:
    run_id = public_session.get("run_id")
    if run_id is not None and (
        not isinstance(run_id, str) or re.fullmatch(r"[a-f0-9]{16}", run_id) is None
    ):
        raise HAAPIError("Invalid public run identity")
    scenario_id = public_session.get("scenario_id")
    if scenario_id is not None and (
        not isinstance(scenario_id, str) or scenario_id not in SCENARIO_IDS
    ):
        raise HAAPIError("Invalid public scenario identity")
    if public_session.get("mode") not in (None, "read_only_preflight"):
        raise HAAPIError("Invalid public execution mode")
    if (
        "started_at" in public_session
        and _safe_utc(public_session["started_at"]) is None
    ):
        raise HAAPIError("Invalid public session timestamp")
    if "route" in public_session:
        _validate_public_route(public_session["route"])
    if "preflight" in public_session:
        _validate_public_preflight(public_session["preflight"])
    if "telemetry" in public_session:
        _validate_public_telemetry(public_session["telemetry"])
    if "runtime_capabilities" in public_session:
        _validate_public_runtime(public_session["runtime_capabilities"])
    if "controls" in public_session:
        _validate_public_controls(public_session["controls"])
    if "test_plan" in public_session and not _valid_public_tier_plan(
        public_session["test_plan"]
    ):
        raise HAAPIError("Invalid public guided tier plan")
    device = public_session.get("device", {})
    _validate_public_device(device)
    _validate_device_runtime_scope(public_session, device)


def _validate_environment_session(name: str, value: dict[str, Any]) -> None:
    expected = {"schema_version", "source_schema_version", "data"}
    if set(value) not in (expected, expected | {"omitted"}):
        raise HAAPIError("Unexpected public JSON fields")
    source_schema = value.get("source_schema_version")
    if source_schema is not None and (
        type(source_schema) is not int or source_schema != 1
    ):
        raise HAAPIError("Unsupported public source schema")
    if "omitted" in value and value["omitted"] != ["unknown_source_fields"]:
        raise HAAPIError("Invalid public omission marker")
    if not isinstance(value["data"], dict):
        raise HAAPIError("Invalid public JSON data")
    allowed = _ENVIRONMENT_FIELDS if name == "environment.json" else _SESSION_FIELDS
    if set(value["data"]) - allowed:
        raise HAAPIError("Unexpected public data fields")
    if name == "environment.json":
        if not _valid_public_facts(value["data"]):
            raise HAAPIError("Unsafe environment values in archive")
        return
    if name != "session.json":
        return
    public_session = value["data"]
    if public_session.get("qualification_status") != "inconclusive":
        raise HAAPIError("Invalid public qualification status")
    _validate_session_fields(public_session)


def _validate_scenario_member(value: dict[str, Any]) -> None:
    if (
        set(value)
        != {
            "schema_version",
            "source_schema_version",
            "scenario_id",
            "qualification_status",
            "steps",
        }
        or value["qualification_status"] != "inconclusive"
        or not isinstance(value["steps"], list)
        or value.get("source_schema_version") != 2
        or value.get("scenario_id") not in SCENARIO_IDS
    ):
        raise HAAPIError("Invalid public scenario schema")
    for row in value["steps"]:
        if (
            not isinstance(row, dict)
            or set(row)
            != {
                "step_id",
                "outcome",
                "target",
                "expected",
                "actual",
                "observation",
                "limitation_reason",
                "evidence",
                "missing_evidence",
                "cleanup_evidence",
                "cleanup_missing_evidence",
                "observation_evidence",
                "missing_observation_evidence",
                "physical_observation",
                "cleanup_physical_observation",
                "started_at_utc",
                "ended_at_utc",
                "elapsed_seconds",
            }
            or not isinstance(row.get("step_id"), str)
            or row.get("step_id") not in STEP_IDS
            or not isinstance(row.get("outcome"), str)
            or row.get("outcome") not in OUTCOMES
            or (
                row.get("target") is not None
                and (
                    not isinstance(row["target"], str)
                    or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", row["target"]) is None
                )
            )
            or (
                row.get("expected") is not None
                and (not isinstance(row["expected"], str) or len(row["expected"]) > 128)
            )
            or row.get("actual")
            not in {
                None,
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
                "yes",
                "no",
                "unable_to_observe",
                "reconnected",
                "ha_stable",
                "ha_recovered",
                "observation_incomplete",
                "completed",
                "pass",
                "fail",
                "inconclusive",
            }
            or not _valid_public_observation(row.get("observation"))
            or row.get("limitation_reason")
            not in {
                None,
                "restart_discontinuity",
                "operator_interruption_or_decline",
                "storage_limit",
                "trace_unavailable",
                "observation_unavailable",
                "precondition_or_observation_incomplete",
            }
            or not isinstance(row.get("evidence"), list)
            or any(
                not isinstance(ref, str)
                or re.fullmatch(r"capture-[0-9]{4}:[1-9][0-9]{0,6}", ref) is None
                for ref in row["evidence"]
            )
            or type(row.get("missing_evidence")) is not bool
            or (not row["evidence"] and not row["missing_evidence"])
            or not isinstance(row.get("cleanup_evidence"), list)
            or any(
                not isinstance(ref, str)
                or re.fullmatch(r"capture-[0-9]{4}:[1-9][0-9]{0,6}", ref) is None
                for ref in row["cleanup_evidence"]
            )
            or type(row.get("cleanup_missing_evidence")) is not bool
            or (not row["cleanup_evidence"] and not row["cleanup_missing_evidence"])
            or not isinstance(row.get("observation_evidence"), list)
            or any(
                not isinstance(ref, str)
                or re.fullmatch(r"capture-[0-9]{4}:[1-9][0-9]{0,6}", ref) is None
                for ref in row["observation_evidence"]
            )
            or type(row.get("missing_observation_evidence")) is not bool
            or (
                not row["observation_evidence"]
                and not row["missing_observation_evidence"]
            )
            or (
                row.get("physical_observation") is not None
                and (
                    not isinstance(row["physical_observation"], str)
                    or row["physical_observation"]
                    not in {"yes", "no", "unable_to_observe"}
                )
            )
            or (
                row.get("cleanup_physical_observation") is not None
                and (
                    not isinstance(row["cleanup_physical_observation"], str)
                    or row["cleanup_physical_observation"]
                    not in {"yes", "no", "unable_to_observe"}
                )
            )
            or (
                row.get("started_at_utc") is not None
                and _safe_utc(row["started_at_utc"]) != row["started_at_utc"]
            )
            or (
                row.get("ended_at_utc") is not None
                and _safe_utc(row["ended_at_utc"]) != row["ended_at_utc"]
            )
            or (
                row.get("elapsed_seconds") is not None
                and (
                    type(row["elapsed_seconds"]) not in (int, float)
                    or not 0 <= row["elapsed_seconds"] <= 86_400
                    or not math.isfinite(row["elapsed_seconds"])
                )
            )
        ):
            raise HAAPIError("Invalid public scenario row")
