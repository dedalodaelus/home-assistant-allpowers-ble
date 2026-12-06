"""Allowlist and sanitize private run facts for public HIL records."""

from __future__ import annotations

from datetime import datetime
import math
import re
from typing import Any

from ...discovery import (
    BINARY_KEYS,
    KNOWN_MODELS,
    SENSOR_KEYS,
    safe_model,
    safe_version,
)
from .plan import _public_tier_plan
from ..schema.common import (
    PREFLIGHT_CHECKS,
    PREFLIGHT_RESULTS,
    PUBLIC_SCHEMA,
    REQUESTED_ROUTES,
    RUNTIME_CAPABILITIES,
    SCENARIO_IDS,
    _safe_fact_value,
)


def _safe_read_only_value(key: str, value: Any) -> int | float | str | None:
    if value is None:
        return None
    if key in BINARY_KEYS:
        return value if isinstance(value, str) and value in {"on", "off"} else None
    if key in {"hardware_version", "firmware_version"}:
        return safe_version(value)
    if key in SENSOR_KEYS and type(value) in (int, float):
        if (
            math.isfinite(value)
            and abs(value) <= 99_999_999
            and re.fullmatch(r"-?\d{1,8}(?:\.\d{1,5})?", str(value))
        ):
            return value
    return None


def _public_read_only_telemetry(source: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(source, dict):
        return {}
    result = {}
    for key in SENSOR_KEYS + BINARY_KEYS:
        record = source.get(key)
        if not isinstance(record, dict):
            continue
        value = _safe_read_only_value(key, record.get("value"))
        verified = record.get("verified") is True and value is not None
        result[key] = {
            "value": value if verified else None,
            "verified": verified,
        }
    return result


def _safe_versioned(source: dict[str, Any], name: str) -> dict[str, Any]:
    """Expose only conservative, non-identifying facts from environment data."""
    keys = {
        "schema_version",
        "collected_at",
        "home_assistant",
        "runner_host",
        "integration",
    }
    result: dict[str, Any] = {
        "schema_version": PUBLIC_SCHEMA,
        "source_schema_version": source.get("schema_version")
        if type(source.get("schema_version")) is int
        else None,
        "data": {},
    }
    if set(source) - keys:
        result["omitted"] = ["unknown_source_fields"]
    if name == "environment.json":
        for group_name in ("home_assistant", "runner_host", "integration"):
            group = source.get(group_name)
            if not isinstance(group, dict):
                continue
            allowed: dict[str, Any] = {}
            for key in (
                "version",
                "installation_type",
                "os",
                "architecture",
                "kernel",
                "cpu",
                "python_version",
                "installed_manifest_version",
                "build_match",
                "runner_checkout_commit",
                "installed_commit",
                "installed_fingerprint",
                "checkout_fingerprint",
                "verification_reason",
            ):
                item = group.get(key)
                if isinstance(item, dict):
                    value = item.get("value")
                    if _safe_fact_value(key, value):
                        allowed[key] = {
                            "value": value,
                            "source": item.get("source")
                            if item.get("source")
                            in {
                                "runner_platform",
                                "runner_runtime",
                                "ha_rest_config",
                                "ha_ws_manifest_get",
                                "runner_repository_manifest",
                                "runner_git_checkout",
                                "ha_ws_hil_build",
                                "runner_integration_files",
                            }
                            else "unknown",
                            "verified": item.get("verified") is True,
                        }
                elif (
                    key == "build_match"
                    and isinstance(item, str)
                    and item in {"verified", "mismatch", "unverified"}
                ):
                    allowed[key] = {
                        "value": item,
                        "source": "runner_build_verification",
                        "verified": item == "verified",
                    }
                elif key == "verification_reason" and _safe_fact_value(
                    key, group.get(key)
                ):
                    allowed[key] = {
                        "value": group[key],
                        "source": "runner_build_verification",
                        "verified": False,
                    }
            result["data"][group_name] = allowed
    else:
        for key in (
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
        ):
            value = source.get(key)
            if (
                key == "run_id"
                and isinstance(value, str)
                and re.fullmatch(r"[a-f0-9]{16}", value)
            ):
                result["data"][key] = value
            elif (
                key == "scenario_id"
                and isinstance(value, str)
                and value in SCENARIO_IDS
            ):
                result["data"][key] = value
            elif key == "qualification_status":
                result["data"][key] = "inconclusive"
            elif key == "mode" and value == "read_only_preflight":
                result["data"][key] = value
            elif key == "route" and isinstance(value, dict):
                observed = value.get("observed")
                route_record: dict[str, Any] = {}
                if (
                    isinstance(observed, dict)
                    and isinstance(observed.get("value"), str)
                    and observed.get("value")
                    in {"local_adapter", "active_proxy", "unverified"}
                ):
                    route_record["observed"] = {
                        "value": observed["value"],
                        "verified": observed.get("verified") is True,
                    }
                requested = value.get("requested")
                if isinstance(requested, str) and requested in REQUESTED_ROUTES:
                    route_record["requested"] = requested
                if route_record:
                    result["data"][key] = route_record
            elif key == "preflight" and isinstance(value, dict):
                preflight = {
                    "overall": value.get("overall")
                    if isinstance(value.get("overall"), str)
                    and value.get("overall") in {"ready", "incomplete", "inconclusive"}
                    else "inconclusive"
                }
                checks = value.get("checks")
                if isinstance(checks, dict):
                    preflight["checks"] = {
                        name: status
                        for name, status in checks.items()
                        if name in PREFLIGHT_CHECKS
                        and isinstance(status, str)
                        and status in PREFLIGHT_RESULTS
                    }
                result["data"][key] = preflight
            elif key == "telemetry":
                telemetry = _public_read_only_telemetry(value)
                if telemetry:
                    result["data"][key] = telemetry
            elif key == "runtime_capabilities" and isinstance(value, dict):
                source_capabilities = value.get("capabilities")
                available = (
                    isinstance(source_capabilities, dict)
                    and value.get("verified") is True
                )
                capabilities = (
                    {
                        name: flag
                        for name, flag in source_capabilities.items()
                        if name in RUNTIME_CAPABILITIES and type(flag) is bool
                    }
                    if available and isinstance(source_capabilities, dict)
                    else {}
                )
                public_runtime = {
                    "available": available,
                    "connected": value.get("connected")
                    if available and type(value.get("connected")) is bool
                    else None,
                    "status_fresh": value.get("status_fresh")
                    if available and type(value.get("status_fresh")) is bool
                    else None,
                    "settings_fresh": value.get("settings_fresh")
                    if available and type(value.get("settings_fresh")) is bool
                    else None,
                    "pending_transaction": value.get("pending_transaction")
                    if available and type(value.get("pending_transaction")) is bool
                    else None,
                    "capabilities": capabilities,
                }
                source_features = value.get("features")
                car_charger_facts = (
                    source_features.get("car_charger")
                    if isinstance(source_features, dict)
                    else None
                )
                if (
                    available
                    and value.get("schema_version") == 2
                    and type(value.get("identity_conflicted")) is bool
                    and type(value.get("session_generation")) is int
                    and value["session_generation"] >= 1
                    and isinstance(car_charger_facts, dict)
                    and type(car_charger_facts.get("runtime_ready")) is bool
                    and car_charger_facts.get("physical_presence")
                    in {"present", "absent", "unknown"}
                ):
                    public_runtime.update(
                        {
                            "schema_version": 2,
                            "verified": True,
                            "identity_conflicted": value["identity_conflicted"],
                            "session_generation": value["session_generation"],
                            "features": {
                                "car_charger": {
                                    "physical_presence": car_charger_facts[
                                        "physical_presence"
                                    ],
                                    "runtime_ready": car_charger_facts["runtime_ready"],
                                }
                            },
                        }
                    )
                    model = value.get("model")
                    hardware_revision = safe_version(value.get("hardware_revision"))
                    firmware_revision = safe_version(value.get("firmware_revision"))
                    if (
                        safe_model(model) == model
                        and model in KNOWN_MODELS
                        and hardware_revision is not None
                        and firmware_revision is not None
                    ):
                        public_runtime.update(
                            {
                                "model": model,
                                "hardware_revision": hardware_revision,
                                "firmware_revision": firmware_revision,
                            }
                        )
                result["data"][key] = public_runtime
            elif key == "controls" and isinstance(value, dict):
                car_charger = value.get("car_charger")
                if (
                    isinstance(car_charger, dict)
                    and type(car_charger.get("available")) is bool
                ):
                    public_control = {"available": car_charger["available"]}
                    if type(car_charger.get("availability_verified")) is bool:
                        public_control["availability_verified"] = car_charger[
                            "availability_verified"
                        ]
                    result["data"][key] = {"car_charger": public_control}
            elif key == "test_plan" and isinstance(value, dict):
                projected = _public_tier_plan(value)
                if projected is not None:
                    result["data"][key] = projected
            elif key == "started_at" and isinstance(value, str):
                try:
                    timestamp = datetime.fromisoformat(value)
                except ValueError:
                    continue
                offset = timestamp.utcoffset()
                if offset is not None and offset.total_seconds() == 0:
                    result["data"][key] = value
        device = source.get("device")
        if isinstance(device, dict):
            projected_device = {}
            for key in ("model", "hardware_version", "firmware_version"):
                record = device.get(key)
                value = record.get("value") if isinstance(record, dict) else None
                if (
                    isinstance(record, dict)
                    and key == "model"
                    and safe_model(value) == value
                    and value in KNOWN_MODELS
                ):
                    projected_device[key] = {
                        "value": value,
                        "source": "ha_device_registry",
                        "verified": record.get("verified") is True,
                    }
                elif key != "model" and isinstance(record, dict):
                    version = safe_version(value)
                    if version is not None:
                        projected_device[key] = {
                            "value": version,
                            "source": "ha_device_registry",
                            "verified": record.get("verified") is True,
                        }
            result["data"]["device"] = projected_device
        result["data"].setdefault("qualification_status", "inconclusive")
    return result
