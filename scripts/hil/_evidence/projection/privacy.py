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
from ...revision import parse_capability_version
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


def _project_environment_fact(key: str, item: Any) -> dict[str, Any] | None:
    if isinstance(item, dict):
        value = item.get("value")
        if not _safe_fact_value(key, value):
            return None
        allowed_sources = {
            "runner_platform",
            "runner_runtime",
            "ha_rest_config",
            "ha_ws_manifest_get",
            "runner_repository_manifest",
            "runner_git_checkout",
            "ha_ws_hil_build",
            "runner_integration_files",
        }
        source = item.get("source")
        return {
            "value": value,
            "source": source if source in allowed_sources else "unknown",
            "verified": item.get("verified") is True,
        }
    if (
        key == "build_match"
        and isinstance(item, str)
        and item
        in {
            "verified",
            "mismatch",
            "unverified",
        }
    ):
        return {
            "value": item,
            "source": "runner_build_verification",
            "verified": item == "verified",
        }
    if key == "verification_reason" and _safe_fact_value(key, item):
        return {
            "value": item,
            "source": "runner_build_verification",
            "verified": False,
        }
    return None


def _project_environment(source: dict[str, Any]) -> dict[str, Any]:
    groups = {}
    fields = (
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
    )
    for group_name in ("home_assistant", "runner_host", "integration"):
        group = source.get(group_name)
        if not isinstance(group, dict):
            continue
        public_group = {}
        for key in fields:
            fact = _project_environment_fact(key, group.get(key))
            if fact is not None:
                public_group[key] = fact
        groups[group_name] = public_group
    return groups


def _project_route(value: dict[str, Any]) -> dict[str, Any] | None:
    observed = value.get("observed")
    route: dict[str, Any] = {}
    if (
        isinstance(observed, dict)
        and isinstance(observed.get("value"), str)
        and observed.get("value") in {"local_adapter", "active_proxy", "unverified"}
    ):
        route["observed"] = {
            "value": observed["value"],
            "verified": observed.get("verified") is True,
        }
    requested = value.get("requested")
    if isinstance(requested, str) and requested in REQUESTED_ROUTES:
        route["requested"] = requested
    return route or None


def _project_preflight(value: dict[str, Any]) -> dict[str, Any]:
    overall = value.get("overall")
    result: dict[str, Any] = {
        "overall": overall
        if isinstance(overall, str)
        and overall in {"ready", "incomplete", "inconclusive"}
        else "inconclusive"
    }
    checks = value.get("checks")
    if isinstance(checks, dict):
        result["checks"] = {
            name: status
            for name, status in checks.items()
            if name in PREFLIGHT_CHECKS
            and isinstance(status, str)
            and status in PREFLIGHT_RESULTS
        }
    return result


def _project_runtime_revisions(value: dict[str, Any]) -> tuple[str | None, str | None]:
    hardware = value.get("hardware_revision")
    firmware = value.get("firmware_revision")
    # Historical snapshots preserve strings only. Private live replies carry
    # raw fields and must substantiate both versions before export.
    if not ({"raw_hardware_revision", "raw_firmware_revision"} & value.keys()):
        return safe_version(hardware), safe_version(firmware)
    hardware, _ = parse_capability_version(hardware, value.get("raw_hardware_revision"))
    firmware, _ = parse_capability_version(firmware, value.get("raw_firmware_revision"))
    if value.get("connected") is not True or value.get("settings_fresh") is not True:
        return None, None
    return hardware, firmware


def _project_runtime_capabilities(value: dict[str, Any]) -> dict[str, Any]:
    source_capabilities = value.get("capabilities")
    available = isinstance(source_capabilities, dict) and value.get("verified") is True
    capabilities = (
        {
            name: flag
            for name, flag in source_capabilities.items()
            if name in RUNTIME_CAPABILITIES and type(flag) is bool
        }
        if available and isinstance(source_capabilities, dict)
        else {}
    )
    public = {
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
    features = value.get("features")
    car_charger = features.get("car_charger") if isinstance(features, dict) else None
    if (
        available
        and value.get("schema_version") == 2
        and type(value.get("identity_conflicted")) is bool
        and type(value.get("session_generation")) is int
        and value["session_generation"] >= 1
        and isinstance(car_charger, dict)
        and type(car_charger.get("runtime_ready")) is bool
        and car_charger.get("physical_presence") in {"present", "absent", "unknown"}
    ):
        public.update(
            {
                "schema_version": 2,
                "verified": True,
                "identity_conflicted": value["identity_conflicted"],
                "session_generation": value["session_generation"],
                "features": {
                    "car_charger": {
                        "physical_presence": car_charger["physical_presence"],
                        "runtime_ready": car_charger["runtime_ready"],
                    }
                },
            }
        )
        model = value.get("model")
        hardware, firmware = _project_runtime_revisions(value)
        if (
            safe_model(model) == model
            and model in KNOWN_MODELS
            and hardware is not None
            and firmware is not None
        ):
            public.update(
                {
                    "model": model,
                    "hardware_revision": hardware,
                    "firmware_revision": firmware,
                }
            )
    return public


def _project_controls(value: dict[str, Any]) -> dict[str, Any] | None:
    car_charger = value.get("car_charger")
    if (
        not isinstance(car_charger, dict)
        or type(car_charger.get("available")) is not bool
    ):
        return None
    public: dict[str, Any] = {"available": car_charger["available"]}
    if type(car_charger.get("availability_verified")) is bool:
        public["availability_verified"] = car_charger["availability_verified"]
    return {"car_charger": public}


def _project_session_field(key: str, value: Any) -> tuple[bool, Any]:
    if key == "run_id":
        valid = (
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{16}", value) is not None
        )
        return (True, value) if valid else (False, None)
    if key == "scenario_id":
        valid = isinstance(value, str) and value in SCENARIO_IDS
        return (True, value) if valid else (False, None)
    if key == "qualification_status":
        return True, "inconclusive"
    if key == "mode":
        return (True, value) if value == "read_only_preflight" else (False, None)
    if key == "route" and isinstance(value, dict):
        route = _project_route(value)
        return (True, route) if route else (False, None)
    if key == "preflight" and isinstance(value, dict):
        return True, _project_preflight(value)
    if key == "telemetry":
        telemetry = _public_read_only_telemetry(value)
        return (True, telemetry) if telemetry else (False, None)
    if key == "runtime_capabilities" and isinstance(value, dict):
        return True, _project_runtime_capabilities(value)
    if key == "controls" and isinstance(value, dict):
        controls = _project_controls(value)
        return (True, controls) if controls is not None else (False, None)
    if key == "test_plan" and isinstance(value, dict):
        plan = _public_tier_plan(value)
        return (True, plan) if plan is not None else (False, None)
    if key == "started_at" and isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError:
            return False, None
        offset = timestamp.utcoffset()
        return (
            (True, value)
            if offset is not None and offset.total_seconds() == 0
            else (False, None)
        )
    return False, None


def _project_device(source: dict[str, Any]) -> dict[str, Any] | None:
    device = source.get("device")
    if not isinstance(device, dict):
        return None
    projected: dict[str, Any] = {}
    for key in ("model", "hardware_version", "firmware_version"):
        record = device.get(key)
        value = record.get("value") if isinstance(record, dict) else None
        if (
            isinstance(record, dict)
            and key == "model"
            and safe_model(value) == value
            and value in KNOWN_MODELS
        ):
            projected[key] = {
                "value": value,
                "source": "ha_device_registry",
                "verified": record.get("verified") is True,
            }
        elif key != "model" and isinstance(record, dict):
            version = safe_version(value)
            if version is not None:
                projected[key] = {
                    "value": version,
                    "source": "ha_device_registry",
                    "verified": record.get("verified") is True,
                }
    return projected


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
        result["data"] = _project_environment(source)
        return result
    session_fields = (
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
    )
    for key in session_fields:
        include, projected = _project_session_field(key, source.get(key))
        if include:
            result["data"][key] = projected
    device = _project_device(source)
    if device is not None:
        result["data"]["device"] = device
    result["data"].setdefault("qualification_status", "inconclusive")
    return result
