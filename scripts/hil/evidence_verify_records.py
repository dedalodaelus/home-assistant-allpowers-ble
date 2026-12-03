"""Validate public environment, session, and scenario member schemas."""

from __future__ import annotations

import math
import re
from typing import Any

from .api import HAAPIError
from .discovery import KNOWN_MODELS
from .evidence_contract_proofs import _safe_utc
from .evidence_schema import (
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
from .evidence_schema_observations import _valid_public_observation
from .evidence_schema_plan import _valid_public_tier_plan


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
    allowed = (
        {"home_assistant", "runner_host", "integration"}
        if name == "environment.json"
        else {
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
    )
    if set(value["data"]) - allowed:
        raise HAAPIError("Unexpected public data fields")
    if name == "environment.json" and not _valid_public_facts(value["data"]):
        raise HAAPIError("Unsafe environment values in archive")
    if (
        name == "session.json"
        and value["data"].get("qualification_status") != "inconclusive"
    ):
        raise HAAPIError("Invalid public qualification status")
    if name == "session.json":
        public_session = value["data"]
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
        if public_session.get("mode") not in (
            None,
            "read_only_preflight",
        ):
            raise HAAPIError("Invalid public execution mode")
        if "device" in public_session and not isinstance(
            public_session["device"], dict
        ):
            raise HAAPIError("Invalid public device metadata")
        if (
            "started_at" in public_session
            and _safe_utc(public_session["started_at"]) is None
        ):
            raise HAAPIError("Invalid public session timestamp")
        if "route" in public_session:
            route = public_session["route"]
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
                        not in {
                            "local_adapter",
                            "active_proxy",
                            "unverified",
                        }
                        or type(observed.get("verified")) is not bool
                    )
                )
            ):
                raise HAAPIError("Invalid public route metadata")
        if "preflight" in public_session:
            preflight = public_session["preflight"]
            if (
                not isinstance(preflight, dict)
                or set(preflight) - {"overall", "checks"}
                or "overall" not in preflight
                or not isinstance(preflight.get("overall"), str)
                or preflight.get("overall")
                not in {"ready", "incomplete", "inconclusive"}
                or (
                    "checks" in preflight
                    and (
                        not isinstance(preflight["checks"], dict)
                        or set(preflight["checks"]) - PREFLIGHT_CHECKS
                        or any(
                            not isinstance(status, str)
                            or status not in PREFLIGHT_RESULTS
                            for status in preflight["checks"].values()
                        )
                    )
                )
            ):
                raise HAAPIError("Invalid public preflight metadata")
        if "telemetry" in public_session:
            telemetry = public_session["telemetry"]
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
        if "runtime_capabilities" in public_session:
            runtime = public_session["runtime_capabilities"]
            runtime_fields = {
                "available",
                "connected",
                "status_fresh",
                "settings_fresh",
                "pending_transaction",
                "capabilities",
            }
            extended_runtime_fields = runtime_fields | {
                "schema_version",
                "verified",
                "identity_conflicted",
                "session_generation",
                "features",
            }
            identity_runtime_fields = extended_runtime_fields | {
                "model",
                "hardware_revision",
                "firmware_revision",
            }
            optional_bools = {
                "connected",
                "status_fresh",
                "settings_fresh",
                "pending_transaction",
            }
            if (
                not isinstance(runtime, dict)
                or set(runtime)
                not in (
                    runtime_fields,
                    extended_runtime_fields,
                    identity_runtime_fields,
                )
                or type(runtime.get("available")) is not bool
                or any(
                    runtime.get(name) is not None and type(runtime[name]) is not bool
                    for name in optional_bools
                )
                or not isinstance(runtime.get("capabilities"), dict)
                or set(runtime["capabilities"]) - RUNTIME_CAPABILITIES
                or any(
                    type(flag) is not bool for flag in runtime["capabilities"].values()
                )
                or (
                    not runtime["available"]
                    and (
                        runtime["capabilities"]
                        or any(runtime[name] is not None for name in optional_bools)
                    )
                )
                or (
                    set(runtime) in (extended_runtime_fields, identity_runtime_fields)
                    and (
                        runtime.get("schema_version") != 2
                        or runtime.get("available") is not True
                        or runtime.get("verified") is not True
                        or type(runtime.get("identity_conflicted")) is not bool
                        or type(runtime.get("session_generation")) is not int
                        or runtime["session_generation"] < 1
                        or not isinstance(runtime.get("features"), dict)
                        or set(runtime["features"]) != {"car_charger"}
                        or not isinstance(runtime["features"]["car_charger"], dict)
                        or set(runtime["features"]["car_charger"])
                        != {"physical_presence", "runtime_ready"}
                        or runtime["features"]["car_charger"].get("physical_presence")
                        not in {"present", "absent", "unknown"}
                        or type(runtime["features"]["car_charger"].get("runtime_ready"))
                        is not bool
                    )
                )
                or (
                    set(runtime) == identity_runtime_fields
                    and (
                        not _is_public_model(runtime.get("model"))
                        or runtime.get("model") not in KNOWN_MODELS
                        or not _is_public_version(runtime.get("hardware_revision"))
                        or not _is_public_version(runtime.get("firmware_revision"))
                    )
                )
            ):
                raise HAAPIError("Invalid public runtime capabilities")
        if "controls" in public_session:
            controls = public_session["controls"]
            if (
                not isinstance(controls, dict)
                or set(controls) != {"car_charger"}
                or not isinstance(controls["car_charger"], dict)
                or set(controls["car_charger"])
                not in (
                    {"available"},
                    {"available", "availability_verified"},
                )
                or type(controls["car_charger"].get("available")) is not bool
                or (
                    "availability_verified" in controls["car_charger"]
                    and type(controls["car_charger"]["availability_verified"])
                    is not bool
                )
            ):
                raise HAAPIError("Invalid public control availability")
        if "test_plan" in public_session and not _valid_public_tier_plan(
            public_session["test_plan"]
        ):
            raise HAAPIError("Invalid public guided tier plan")
        device = public_session.get("device", {})
        if set(device) - {"model", "hardware_version", "firmware_version"}:
            raise HAAPIError("Unexpected public device metadata")
        for key, fact in device.items():
            if (
                not isinstance(fact, dict)
                or set(fact) != {"value", "source", "verified"}
                or fact.get("source") != "ha_device_registry"
                or type(fact.get("verified")) is not bool
                or (
                    key == "model"
                    and (
                        not isinstance(fact.get("value"), str)
                        or not _is_public_model(fact["value"])
                    )
                )
                or (key != "model" and not _is_public_version(fact.get("value")))
            ):
                raise HAAPIError("Unsafe public device values")
        runtime = public_session.get("runtime_capabilities", {})
        identity_fields = {
            "model",
            "hardware_revision",
            "firmware_revision",
        }
        if isinstance(runtime, dict) and identity_fields <= set(runtime):
            plan = public_session.get("test_plan", {})
            plan_device = plan.get("device") if isinstance(plan, dict) else None
            scope_links = (
                isinstance(plan_device, dict)
                and isinstance(device, dict)
                and device.get("model", {}).get("verified") is True
                and device.get("hardware_version", {}).get("verified") is True
                and device.get("firmware_version", {}).get("verified") is True
                and plan_device.get("model") == runtime.get("model")
                and plan_device.get("hardware_revision")
                == runtime.get("hardware_revision")
                and plan_device.get("firmware_revision")
                == runtime.get("firmware_revision")
                and device.get("model", {}).get("value") == runtime.get("model")
                and device.get("hardware_version", {}).get("value")
                == runtime.get("hardware_revision")
                and device.get("firmware_version", {}).get("value")
                == runtime.get("firmware_revision")
            )
            if not scope_links:
                raise HAAPIError("Public runtime identity does not match the run scope")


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
