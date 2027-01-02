"""Diagnostics payload and redaction tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import json
from typing import Any, cast

import pytest

from custom_components.allpowers_ble import diagnostics
from custom_components.allpowers_ble.device_client.models import (
    DiagnosticReading,
    DiagnosticRecovery,
    DiagnosticRoute,
    DiagnosticSummary,
    DiagnosticTelemetry,
)
from custom_components.allpowers_ble.protocol import WorkMode
from tests.ha_stubs import ConfigEntry, ConfigEntryState, DeviceEntry
from tests.helpers import ADDRESS, configured_entry


@pytest.mark.asyncio
async def test_config_entry_diagnostics_redact_address_and_serialize_state() -> None:
    entry, client, _, hass = configured_entry()
    entry.data.update(
        {
            "registry_id": "1234567890abcdef1234567890abcdef",
            "previous_registry_id": "11:22:33:44:55:66",
            "entity_id_prefix": "1234567890abcdef1234567890abcdef",
            "passive_address": "11:22:33:44:55:66",
        }
    )
    client.set_snapshot(
        replace(
            client.snapshot(),
            session_hardware_version="0.3",
            session_raw_hardware_version=0x03,
        )
    )

    payload = await cast(Any, diagnostics.async_get_config_entry_diagnostics)(
        hass, entry
    )

    assert payload["entry"]["data"]["address"] == "**REDACTED**"
    assert payload["entry"]["data"]["registry_id"] == "**REDACTED**"
    assert payload["entry"]["data"]["previous_registry_id"] == "**REDACTED**"
    assert payload["entry"]["data"]["entity_id_prefix"] == "**REDACTED**"
    assert payload["entry"]["data"]["passive_address"] == "**REDACTED**"
    assert payload["entry"]["title"] == "**REDACTED_NAME**"
    assert "device_name" not in payload["entry"]["data"]
    assert payload["entry"]["options"]["status_interval"] == 20
    assert payload["model_support"]["model"] == "R600"
    assert payload["model_support"]["classification"] == "verified"
    assert payload["model_support"]["profile"] == "r600-hw-0.3"
    assert payload["model_support"]["capabilities"]["write_output_controls"]
    assert payload["snapshot"]["advertised_name"] == "**REDACTED_NAME**"
    assert payload["snapshot"]["last_error"] == {
        "category": "RuntimeError",
        "detail": "synthetic error",
    }
    assert payload["snapshot"]["settings"]["work_mode"] == 1
    assert payload["snapshot"]["last_packet_at"].endswith("+00:00")
    assert payload["protocol"]["safety"]["preserve_unknown_settings_bits"]
    assert ADDRESS not in str(payload)
    assert "ALLPOWERS R600" not in str(payload)


@pytest.mark.asyncio
async def test_device_diagnostics_include_registry_metadata() -> None:
    entry, _, _, hass = configured_entry()
    device = DeviceEntry(name="Garage", model="R600", manufacturer="ALLPOWERS")

    payload = await cast(Any, diagnostics.async_get_device_diagnostics)(
        hass, entry, device
    )

    assert payload["device_registry"]["name"] == "**REDACTED_NAME**"
    assert payload["device_registry"]["model"] == "R600"
    assert payload["device_registry"]["manufacturer"] == "ALLPOWERS"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title", ["R600", "r600", "ALLPOWERS R600", "ALLPOWERS", "hw", "0.3", "Garage"]
)
async def test_device_diagnostics_preserve_only_public_vocabulary(
    title: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry, client, _, hass = configured_entry()
    entry.title = title
    entry.data["device_name"] = "bluez"
    device = DeviceEntry(name="verified", model="R600", manufacturer="ALLPOWERS")
    client.set_snapshot(
        replace(
            client.snapshot(),
            last_error=f"BleakError: {title} and bluez lost {ADDRESS}",
            session_hardware_version="0.3",
            session_raw_hardware_version=3,
        )
    )
    route = DiagnosticRoute("verified", "local_adapter", "bluez", "bluez_device_path")
    monkeypatch.setattr(
        client, "diagnostic_summary", lambda: DiagnosticSummary(123.0, route=route)
    )

    raw = await cast(Any, diagnostics.async_get_device_diagnostics)(hass, entry, device)
    encoded = json.dumps(raw)
    payload = json.loads(encoded)
    assert ADDRESS not in encoded
    assert "ALLPOWERS R600" not in encoded
    assert payload["entry"]["title"] == "**REDACTED_NAME**"
    assert payload["device_registry"] == {
        "name": "**REDACTED_NAME**",
        "model": "R600",
        "manufacturer": "ALLPOWERS",
    }
    assert payload["snapshot"]["last_error"]["detail"] == (
        "**REDACTED_NAME** and **REDACTED_NAME** lost **REDACTED_ADDRESS**"
    )
    assert payload["model_support"]["model"] == "R600"
    assert payload["model_support"]["profile"] == "r600-hw-0.3"
    assert payload["model_support"]["classification"] == "verified"
    assert payload["runtime"]["route"] == {
        "state": "verified",
        "observed_route": "local_adapter",
        "backend_kind": "bluez",
        "evidence": "bluez_device_path",
    }


@pytest.mark.asyncio
async def test_diagnostics_redact_unknown_values_even_at_public_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, client, _, hass = configured_entry()
    entry.title = "Private site"
    forged_value = f"Private site {ADDRESS}"
    resolve = diagnostics.resolve_session_model_support

    def forged_support(*args: Any, **kwargs: Any) -> Any:
        return replace(
            resolve(*args, **kwargs),
            model=forged_value,
            profile=forged_value,
            classification=forged_value,
            evidence=forged_value,
        )

    monkeypatch.setattr(diagnostics, "resolve_session_model_support", forged_support)
    route = DiagnosticRoute(evidence=cast(Any, forged_value))
    monkeypatch.setattr(
        client, "diagnostic_summary", lambda: DiagnosticSummary(123.0, route=route)
    )
    device = DeviceEntry(
        name="Private site",
        model=f"R600 {forged_value}",
        manufacturer=f"ALLPOWERS {forged_value}",
    )
    raw = await cast(Any, diagnostics.async_get_device_diagnostics)(hass, entry, device)
    encoded = json.dumps(raw)
    assert "Private site" not in encoded
    assert ADDRESS not in encoded
    payload = json.loads(encoded)
    redacted = "**REDACTED_NAME** **REDACTED_ADDRESS**"
    for field in ("model", "profile", "classification", "evidence"):
        assert payload["model_support"][field] == redacted
    assert payload["runtime"]["route"]["evidence"] == redacted
    assert payload["device_registry"] == {
        "name": "**REDACTED_NAME**",
        "model": f"R600 {redacted}",
        "manufacturer": f"ALLPOWERS {redacted}",
    }


@pytest.mark.asyncio
async def test_diagnostics_without_runtime_data() -> None:
    _, _, _, hass = configured_entry()
    entry: ConfigEntry[Any] = ConfigEntry(
        title="Private site", data={"address": ADDRESS}
    )
    raw = await cast(Any, diagnostics.async_get_config_entry_diagnostics)(hass, entry)
    payload = json.loads(json.dumps(raw))
    assert payload["runtime"] == {"available": False}
    assert "snapshot" not in payload
    assert payload["entry"]["state"] == "not_loaded"
    assert payload["entry"]["title"] == "**REDACTED_NAME**"
    assert payload["entry"]["data"]["address"] == "**REDACTED**"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reading", "profile"),
    [
        (DiagnosticReading("current_session_fresh", 1.0), "r600-hw-0.3"),
        (DiagnosticReading("historical"), "r600-unverified-revision"),
    ],
)
async def test_diagnostics_fall_back_to_revision_only_from_current_settings(
    reading: DiagnosticReading, profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry, client, _, hass = configured_entry()
    monkeypatch.setattr(
        client,
        "diagnostic_summary",
        lambda: DiagnosticSummary(
            123.0, telemetry=DiagnosticTelemetry(settings=reading)
        ),
    )
    payload = await cast(Any, diagnostics.async_get_config_entry_diagnostics)(
        hass, entry
    )
    assert payload["model_support"]["profile"] == profile


@pytest.mark.asyncio
@pytest.mark.parametrize("reason_is_last_error", [True, False])
async def test_diagnostics_keep_terminal_reason_out_of_last_error(
    reason_is_last_error: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry, client, _, hass = configured_entry()
    reason = "Private GATT cleanup detail"
    client.runtime_failure_reason = reason
    client.set_snapshot(
        replace(
            client.snapshot(),
            last_error=reason
            if reason_is_last_error
            else "TimeoutError: status request",
        )
    )
    monkeypatch.setattr(
        client,
        "diagnostic_summary",
        lambda: DiagnosticSummary(
            123.0, recovery=DiagnosticRecovery(terminal_failure=True)
        ),
    )
    payload = await cast(Any, diagnostics.async_get_config_entry_diagnostics)(
        hass, entry
    )
    assert payload["runtime"]["recovery"]["terminal_failure"] is True
    assert reason not in json.dumps(payload)
    assert payload["snapshot"]["last_error"] == (
        {"category": "RuntimeError"}
        if reason_is_last_error
        else {"category": "TimeoutError", "detail": "status request"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_unload", [False, True])
async def test_diagnostics_expose_core_state_and_restart_requirement(
    failed_unload: bool,
) -> None:
    entry, _, _, hass = configured_entry()
    entry.state = (
        ConfigEntryState.FAILED_UNLOAD if failed_unload else ConfigEntryState.LOADED
    )
    payload = await cast(Any, diagnostics.async_get_config_entry_diagnostics)(
        hass, entry
    )
    assert payload["entry"]["state"] == entry.state.value
    assert payload["entry"]["restart_required"] is failed_unload


@pytest.mark.asyncio
async def test_diagnostics_report_conflicted_identity_as_read_only() -> None:
    entry, _, _, hass = configured_entry()
    entry.data["device_identity_conflict"] = True

    payload = await cast(Any, diagnostics.async_get_config_entry_diagnostics)(
        hass, entry
    )

    assert payload["model_support"]["classification"] == "identity_conflict"
    assert not payload["model_support"]["capabilities"]["write_output_controls"]


@pytest.mark.asyncio
async def test_diagnostics_recursively_redact_nested_identifiers() -> None:
    payload = {
        "snapshot": {
            "last_error": "BleakError: route 112233445566 lost for Living room R600",
            "nested": {
                "text": "adapter saw aa-bb-cc-dd-ee-ff with ALLPOWERS R600",
                "list": ["11:22:33:44:55:66", "AP R600"],
            },
        }
    }

    sanitized = diagnostics._sanitize_diagnostics(
        payload, {"ALLPOWERS R600", "AP R600", "Living room R600"}
    )

    assert sanitized["snapshot"]["nested"]["text"] == (
        "adapter saw **REDACTED_ADDRESS** with **REDACTED_NAME**"
    )
    assert sanitized["snapshot"]["nested"]["list"] == [
        "**REDACTED_ADDRESS**",
        "**REDACTED_NAME**",
    ]
    assert sanitized["snapshot"]["last_error"] == {
        "category": "BleakError",
        "detail": "route **REDACTED_ADDRESS** lost for **REDACTED_NAME**",
    }


def test_sanitize_last_error_supports_edge_cases() -> None:
    assert diagnostics._sanitize_last_error(None, {"name"}) is None

    result_empty_detail = diagnostics._sanitize_last_error("TimeoutError:", set())
    assert result_empty_detail == {"category": "TimeoutError"}

    result_without_category = diagnostics._sanitize_last_error(
        "probe failed for aa:bb:cc:dd:ee:ff", set()
    )
    assert result_without_category == {
        "category": "RuntimeError",
        "detail": "probe failed for **REDACTED_ADDRESS**",
    }

    result_with_non_exception_prefix = diagnostics._sanitize_last_error(
        "Warning: AP R600 unstable", {"AP R600"}
    )
    assert result_with_non_exception_prefix == {
        "category": "RuntimeError",
        "detail": "Warning: **REDACTED_NAME** unstable",
    }


def test_sanitize_text_ignores_empty_sensitive_name_entries() -> None:
    assert diagnostics._sanitize_text("safe", {""}) == "safe"


def test_serialize_handles_nested_values() -> None:
    now = datetime.now(UTC)
    value = {
        "mode": WorkMode.FAST,
        "when": now,
        "sequence": (WorkMode.MUTE, {WorkMode.STANDARD}),
        "plain": 7,
    }

    serialized = diagnostics._serialize(value)

    assert serialized["mode"] == 2
    assert serialized["when"] == now.isoformat()
    assert serialized["sequence"][0] == 0
    assert serialized["sequence"][1] == [1]
    assert serialized["plain"] == 7
