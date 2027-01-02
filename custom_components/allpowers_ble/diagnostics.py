"""Diagnostics support for ALLPOWERS BLE."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
import re
from typing import Any, get_args

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import (
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_DEVICE_NAME,
    CONF_ENTITY_ID_PREFIX,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_PASSIVE_ADDRESS,
    CONF_REGISTRY_ID,
    MANUFACTURER,
)
from .coordinator import AllpowersConfigEntry
from .device_client.model_support import (
    FallbackProfile,
    MODEL_FEATURE_PROFILES,
    ModelClassification,
    is_public_model_display,
    resolve_session_model_support,
)

from .device_client.models import (
    BackendKind,
    DiagnosticRouteState,
    DiagnosticTelemetryState,
    Route,
    RouteEvidence,
)

# Keep the diagnostics resolver patch point stable for sanitizer tests/consumers.
resolve_runtime_model_support = resolve_session_model_support

TO_REDACT = {
    CONF_ADDRESS,
    CONF_PASSIVE_ADDRESS,
    CONF_REGISTRY_ID,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_ENTITY_ID_PREFIX,
}
REDACTED_NAME = "**REDACTED_NAME**"
REDACTED_ADDRESS = "**REDACTED_ADDRESS**"
_SENSITIVE_NAME_FIELDS = {
    "advertised_name",
    "device_identity",
    "device_name",
    "model_identity",
    "name",
    "title",
}
_LAST_ERROR_FIELD = "last_error"
_EXCEPTION_TYPE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)$")
_BLE_COLON_OR_HYPHEN_RE = re.compile(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b")
_BLE_PLAIN_HEX_RE = re.compile(r"(?i)\b[0-9a-f]{12}\b")
_TELEMETRY_STATES = frozenset(get_args(DiagnosticTelemetryState))
_PUBLIC_VOCABULARY = {
    ("device_registry", "manufacturer"): frozenset({MANUFACTURER}),
    ("model_support", "classification"): frozenset(ModelClassification),
    ("model_support", "profile"): frozenset(MODEL_FEATURE_PROFILES)
    | frozenset(FallbackProfile),
    ("runtime", "route", "state"): frozenset(get_args(DiagnosticRouteState)),
    ("runtime", "route", "observed_route"): frozenset(get_args(Route)),
    ("runtime", "route", "backend_kind"): frozenset(get_args(BackendKind)),
    ("runtime", "route", "evidence"): frozenset(get_args(RouteEvidence)),
    ("runtime", "telemetry", "status", "state"): _TELEMETRY_STATES,
    ("runtime", "telemetry", "settings", "state"): _TELEMETRY_STATES,
    ("runtime", "command_readiness", "[]", "control"): frozenset(
        {
            "ac_output",
            "dc_output",
            "light_output",
            "eco_mode",
            "work_mode",
            "eco_timeout",
            "car_charger",
            "settings_keepalive",
        }
    ),
    ("runtime", "command_readiness", "[]", "group"): frozenset({"output", "settings"}),
    ("runtime", "command_readiness", "[]", "reason"): frozenset(
        {
            "ready",
            "revoked",
            "disconnected",
            "confirmation_pending",
            "confirmation_timed_out",
            "ambiguous_state",
            "stale_telemetry",
            "semantic_validation",
            "unsupported_capability",
        }
    ),
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: AllpowersConfigEntry,
) -> dict[str, Any]:
    """Return redacted config-entry and transport diagnostics."""
    del hass
    return _diagnostics_payload(entry)


async def async_get_device_diagnostics(
    hass: HomeAssistant,
    entry: AllpowersConfigEntry,
    device: DeviceEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a device-registry entry."""
    del hass
    return _diagnostics_payload(entry, device=device)


def _diagnostics_payload(
    entry: AllpowersConfigEntry,
    *,
    device: DeviceEntry | None = None,
) -> dict[str, Any]:
    runtime = getattr(entry, "runtime_data", None)
    payload: dict[str, Any] = {
        "entry": {
            "title": entry.title,
            "state": entry.state.value,
            "restart_required": entry.state is ConfigEntryState.FAILED_UNLOAD,
            "data": dict(entry.data),
            "options": (
                runtime.client.options.as_dict()
                if runtime is not None
                else dict(entry.options)
            ),
        },
        "runtime": {"available": False},
        "protocol": {
            "safety": {
                "combined_output_writes": True,
                "preserve_unknown_settings_bits": True,
                "requires_fresh_status_for_output_writes": True,
                "requires_fresh_settings_for_settings_writes": True,
            }
        },
    }
    payload["entry"]["data"].pop(CONF_DEVICE_NAME, None)
    names = [entry.title, entry.data.get(CONF_DEVICE_NAME)]
    if device is not None:
        names.append(device.name)
        payload["device_registry"] = {
            "name": device.name,
            "model": device.model,
            "manufacturer": device.manufacturer,
        }
    if runtime is not None:
        client = runtime.client
        snapshot = client.snapshot()
        summary = client.diagnostic_summary()
        names.append(snapshot.advertised_name)
        settings_fresh = summary.telemetry.settings.state == "current_session_fresh"
        support = resolve_runtime_model_support(
            snapshot.model_identity,
            session_revision=(
                (
                    snapshot.session_hardware_version,
                    snapshot.session_raw_hardware_version,
                )
                if snapshot.session_hardware_version is not None
                or snapshot.session_raw_hardware_version is not None
                else None
            ),
            settings=snapshot.settings,
            settings_fresh=settings_fresh,
            identity_conflicted=(
                snapshot.identity_conflicted
                or entry.data.get(CONF_DEVICE_IDENTITY_CONFLICT, False)
            ),
        )
        payload["model_support"] = asdict(support)
        serialized_snapshot = _serialize(snapshot)
        # The failure identity is local to the client and only used for Repairs.
        serialized_snapshot.pop("connection_failure", None)
        if (
            summary.recovery.terminal_failure
            and snapshot.last_error == client.runtime_failure_reason
        ):
            # The terminal reason is also stored as the last error by the supervisor.
            serialized_snapshot["last_error"] = "RuntimeError:"
        payload["snapshot"] = serialized_snapshot
        payload["runtime"] = {"available": True, **_serialize(summary)}
    redacted_payload = async_redact_data(payload, TO_REDACT)
    return _sanitize_diagnostics(
        redacted_payload, {str(name) for name in names if name}
    )


def _sanitize_diagnostics(
    value: Any, sensitive_names: set[str], path: tuple[str, ...] = ()
) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str in _SENSITIVE_NAME_FIELDS:
                sanitized[key_str] = REDACTED_NAME
                continue
            if key_str == _LAST_ERROR_FIELD:
                sanitized[key_str] = _sanitize_last_error(item, sensitive_names)
                continue
            sanitized[key_str] = _sanitize_diagnostics(
                item, sensitive_names, (*path, key_str)
            )
        return sanitized
    if isinstance(value, list):
        return [
            _sanitize_diagnostics(item, sensitive_names, (*path, "[]"))
            for item in value
        ]
    if isinstance(value, str):
        if _is_public_value(path, value):
            return value
        return _sanitize_text(value, sensitive_names)
    return value


def _is_public_value(path: tuple[str, ...], value: str) -> bool:
    if path in {("model_support", "model"), ("device_registry", "model")}:
        return is_public_model_display(value)
    return value in _PUBLIC_VOCABULARY.get(path, ())


def _sanitize_last_error(value: Any, sensitive_names: set[str]) -> Any:
    if not isinstance(value, str):
        return value
    category: str | None = None
    detail = value
    if ":" in value:
        maybe_category, maybe_detail = value.split(":", maxsplit=1)
        maybe_category = maybe_category.strip()
        if _EXCEPTION_TYPE_RE.match(maybe_category):
            category = maybe_category
            detail = maybe_detail.strip()
    if category is None:
        category = "RuntimeError"
    result: dict[str, str] = {"category": category}
    sanitized_detail = _sanitize_text(detail, sensitive_names)
    if sanitized_detail:
        result["detail"] = sanitized_detail
    return result


def _sanitize_text(text: str, sensitive_names: set[str]) -> str:
    sanitized = _BLE_COLON_OR_HYPHEN_RE.sub(REDACTED_ADDRESS, text)
    sanitized = _BLE_PLAIN_HEX_RE.sub(REDACTED_ADDRESS, sanitized)
    for sensitive_name in sensitive_names:
        if not sensitive_name:
            continue
        sanitized = re.sub(
            re.escape(sensitive_name),
            REDACTED_NAME,
            sanitized,
            flags=re.IGNORECASE,
        )
    return sanitized


def _serialize(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {key: _serialize(item) for key, item in asdict(value).items()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _serialize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_serialize(item) for item in value]
    return value
