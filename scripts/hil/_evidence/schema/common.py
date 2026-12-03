"""Canonical public HIL schema values and strict scalar predicates."""

from __future__ import annotations

import ipaddress
import json
import math
import re
from typing import Any

from ...discovery import BINARY_KEYS, SENSOR_KEYS, safe_model, safe_version
from ...scenarios import load_scenarios


PUBLIC_SCHEMA = 2
MAX_FILE = 2 * 1024 * 1024
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_MEMBERS = 16
BRONZE_STATUS_REQUEST = "a565b1000106010000000000"
PUBLIC_NAMES = {
    "environment.json",
    "session.json",
    "scenarios.json",
    "events.jsonl",
    "frames.jsonl",
    "manifest.json",
    "report.md",
    "tier-execution.json",
    "tier-artifacts.json",
    "tier-bronze-read-only.json",
}


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"Duplicate JSON object key: {key}")
        value[key] = item
    return value


def _load_public_json(raw: bytes) -> Any:
    return json.loads(raw, object_pairs_hook=_reject_duplicate_json_keys)


OUTCOMES = {"pass", "fail", "inconclusive", "skipped", "not_applicable"}
EVENT_NAMES = {
    "capture_started",
    "connect_attempt",
    "connect_succeeded",
    "connect_failed",
    "disconnect",
    "notification_received",
    "notification_decoded",
    "write_attempt",
    "write_ok",
    "write_failed",
    "route_observed",
    "capture_stopped",
    "probe_started",
    "probe_succeeded",
    "probe_failed",
    "status_request",
    "connected",
    "disconnected",
    "transaction_inherited",
    "transaction_accepted",
    "transaction_submitted",
    "transaction_failed",
    "transaction_confirmed",
    "transaction_rejected",
    "transaction_timed_out",
    "transaction_abandoned",
    "control_rejected",
    "model_profile_selected",
    "probe_armed",
    "probe_status_received",
    "probe_settings_received",
    "probe_gatt_rejected",
    "probe_gatt_validated",
    "probe_notify_failed",
    "probe_notify_started",
    "write_error",
    "write_rejected",
    "write_unexpected_error",
    "probe_status_timeout",
    "probe_notify_stopped",
    "probe_notify_stop_failed",
    "probe_disconnect_failed",
    "client_stopped",
}
PUBLIC_EVENT_NAMES = EVENT_NAMES | {"status_data_decoded"}
DECLARATIONS = load_scenarios()
SCENARIO_IDS = {scenario.id for scenario in DECLARATIONS}
DECLARATION_BY_ID = {scenario.id: scenario for scenario in DECLARATIONS}
STEP_IDS = {step["id"] for scenario in DECLARATIONS for step in scenario.steps}
STEP_IDS.update(
    {
        "settings_preflight",
        "output_preflight",
        "restore_original",
        "baseline",
        "operator_action",
        "recovered_session",
        "resume",
        "interrupted",
        "soak_segment",
    }
)
TIER_STEP_IDS = {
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
REQUESTED_ROUTES = {"auto", "local_adapter", "active_proxy"}
PREFLIGHT_CHECKS = {"entry_loaded", "connected", "telemetry_fresh"}
PREFLIGHT_RESULTS = {"ready", "incomplete", "unknown"}
RUNTIME_CAPABILITIES = {
    "read_telemetry",
    "write_output_controls",
    "write_settings_controls",
    "write_settings_keepalive",
    "car_charger_enabled",
}


def _is_public_read_only_value(key: str, value: Any) -> bool:
    """Return whether a value is already in its canonical public form."""
    if value is None:
        return True
    if key in BINARY_KEYS:
        return isinstance(value, str) and value in {"on", "off"}
    if key in {"hardware_version", "firmware_version"}:
        return safe_version(value) == value
    return bool(
        key in SENSOR_KEYS
        and type(value) in (int, float)
        and math.isfinite(value)
        and abs(value) <= 99_999_999
        and re.fullmatch(r"-?\d{1,8}(?:\.\d{1,5})?", str(value))
    )


def _is_public_model(value: Any) -> bool:
    return isinstance(value, str) and safe_model(value) == value


def _is_public_version(value: Any) -> bool:
    return isinstance(value, str) and safe_version(value) == value


def _declared_public_target_expected(
    scenario_id: str, step_id: str, public_expected: Any, pre_state: Any
) -> tuple[str | None, str | None]:
    """Return declaration-backed public target/expectation without projection."""
    declaration = DECLARATION_BY_ID.get(scenario_id)
    declared_step_id = step_id
    if step_id == "soak_segment":
        declared_step_id = {
            "soak_24h_observation": "periodic_observation",
            "short_stability_observation": "short_observation",
        }.get(scenario_id, step_id)
    declared_step = (
        next(
            (item for item in declaration.steps if item.get("id") == declared_step_id),
            None,
        )
        if declaration is not None
        else None
    )
    target = declared_step.get("target") if declared_step is not None else None
    expected = declared_step.get("expected") if declared_step is not None else None
    if (
        scenario_id == "settings_eco_mode"
        and step_id == "eco_mode_on"
        and expected == "on"
        and public_expected == "off"
        and pre_state == "on"
    ):
        expected = "off"
    if not isinstance(target, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", target):
        target = None
    if not isinstance(expected, str) or not 0 < len(expected) <= 128:
        expected = None
    return target, expected


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"Duplicate JSON object key: {key}")
        value[key] = item
    return value


def _load_public_json(raw: bytes) -> Any:
    return json.loads(raw, object_pairs_hook=_reject_duplicate_json_keys)


def _safe_fact_value(key: str, value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if re.search(
        r"(?i)(?:token|secret|password|credential|bearer|ssid|hostname)", value
    ):
        return False
    if re.search(r"(?i)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}", value):
        return False
    if re.search(r"(?i)(?<![0-9a-f])[0-9a-f]{12}(?![0-9a-f])", value):
        return False
    if re.search(
        r"(?i)(?<![a-z0-9_-])(?:[a-z0-9](?:[a-z0-9-]{0,62})\.)+[a-z]{2,63}(?![a-z0-9_-])",
        value,
    ):
        return False
    for match in re.finditer(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)", value):
        try:
            ipaddress.ip_address(match.group())
        except ValueError:
            continue
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        return False
    if key == "cpu":
        return (
            re.fullmatch(r"(?:Intel|AMD|Apple|ARM)[A-Za-z0-9_.+ -]{0,50}", value)
            is not None
        )
    if key == "architecture":
        return value in {
            "x86_64",
            "AMD64",
            "aarch64",
            "arm64",
            "armv7l",
            "i386",
            "i686",
        }
    if key == "os":
        return value in {"Linux", "Darwin", "Windows", "FreeBSD"}
    if key == "installation_type":
        return value in {
            "Home Assistant OS",
            "Home Assistant Container",
            "Home Assistant Supervised",
            "Home Assistant Core",
        }
    if key == "build_match":
        return value in {"verified", "mismatch", "unverified"}
    if key in {"version", "installed_manifest_version", "python_version", "kernel"}:
        return re.fullmatch(r"[0-9][A-Za-z0-9_.+-]{0,31}", value) is not None
    if key in {"runner_checkout_commit", "installed_commit"}:
        return re.fullmatch(r"[a-f0-9]{40}", value) is not None
    if key in {"installed_fingerprint", "checkout_fingerprint"}:
        return re.fullmatch(r"[a-f0-9]{64}", value) is not None
    if key == "verification_reason":
        return value in {
            "checkout has local modifications",
            "checkout subtree is dirty or Git attribution is unavailable",
            "installed integration files differ from checkout",
            "installed fingerprint endpoint unavailable or invalid",
            "checkout integration files could not be scanned",
            "checkout commit unavailable",
            "checkout Git commit unavailable or invalid",
            "installed integration fingerprint could not be compared",
            "installed and checkout manifest versions differ",
        }
    return False


def _valid_status_measurement(value: Any) -> bool:
    return bool(
        isinstance(value, dict)
        and set(value) == {"battery", "input_power", "output_power", "remaining_time"}
        and all(type(item) is int and 0 <= item <= 65_535 for item in value.values())
        and value["battery"] <= 100
    )


def _valid_public_facts(groups: dict[str, Any]) -> bool:
    fact_names = {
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
    }
    sources = {
        "runner_platform",
        "runner_runtime",
        "ha_rest_config",
        "ha_ws_manifest_get",
        "runner_repository_manifest",
        "runner_git_checkout",
        "ha_ws_hil_build",
        "runner_integration_files",
        "runner_build_verification",
        "unknown",
    }
    if set(groups) - {"home_assistant", "runner_host", "integration"}:
        return False
    for group in groups.values():
        if not isinstance(group, dict) or set(group) - fact_names:
            return False
        for fact_name, fact in group.items():
            if not isinstance(fact, dict) or set(fact) != {
                "value",
                "source",
                "verified",
            }:
                return False
            if (
                fact.get("source") not in sources
                or type(fact.get("verified")) is not bool
            ):
                return False
            if not _safe_fact_value(fact_name, fact["value"]):
                return False
    return True
