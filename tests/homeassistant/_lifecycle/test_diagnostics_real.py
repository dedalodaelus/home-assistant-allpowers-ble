"""Native Home Assistant downloads through the real integration and client."""

from __future__ import annotations

import asyncio
import json
from time import monotonic
from types import SimpleNamespace
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.allpowers_ble import client as client_module, diagnostics
from custom_components.allpowers_ble.const import CONFIG_ENTRY_MINOR_VERSION, DOMAIN
from custom_components.allpowers_ble.coordinator import AllpowersConfigEntry
from custom_components.allpowers_ble.device_client.models import ConnectedRoute
from tests._client_runtime.support import AutoStatusClient, _emit_fake_callback
from tests._client_runtime.support import Services
from tests._support.r600_station import R600Station
from tests.helpers import ADDRESS
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant


async def _download_both(
    hass: HomeAssistant, entry: AllpowersConfigEntry, device: dr.DeviceEntry
) -> dict[str, Any]:
    config_payload = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    device_payload = await diagnostics.async_get_device_diagnostics(hass, entry, device)
    device_json = json.dumps(device_payload)
    downloaded = json.loads(device_json)
    assert downloaded.pop("device_registry")["name"] == "**REDACTED_NAME**"
    assert downloaded == json.loads(json.dumps(config_payload))
    for private in (
        ADDRESS,
        "private adapter",
        "private proxy",
        "adapter_id",
        "proxy_id",
    ):
        assert private not in device_json
    return downloaded


@pytest.mark.asyncio
async def test_native_download_includes_sanitized_readiness_contract(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(apply_commands=False)
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        ADDRESS,
        title="R600 EEFF",
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = entry.runtime_data.client
    await client.async_set_ac(True)
    await hass.async_block_till_done()
    sample_time = client._loop_time()
    monkeypatch.setattr(client, "_loop_time", lambda: sample_time)
    monkeypatch.setattr(
        diagnostics, "_sanitize_text", lambda _text, _names: "untrusted text"
    )
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    downloaded = await _download_both(hass, entry, device)

    readiness = downloaded["runtime"]["command_readiness"]
    assert len(readiness) == 8
    by_control = {item["control"]: item for item in readiness}
    assert by_control["ac_output"] == {
        "control": "ac_output",
        "group": "output",
        "ready": False,
        "reason": "confirmation_pending",
    }
    assert by_control["eco_mode"] == {
        "control": "eco_mode",
        "group": "settings",
        "ready": True,
        "reason": None,
    }

    registry = er.async_get(hass)
    address_key = ADDRESS
    output_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{address_key}_ac_output"
    )
    settings_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{address_key}_eco_mode"
    )
    assert output_id is not None and settings_id is not None
    output_state = hass.states.get(output_id)
    settings_state = hass.states.get(settings_id)
    assert output_state is not None and settings_state is not None
    assert output_state.attributes["command_readiness"] == "confirmation_pending"
    assert settings_state.attributes["command_readiness"] == "ready"
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]


@pytest.mark.parametrize(
    (
        "next_route",
        "expected_state",
        "expected_route",
        "expected_backend",
        "expected_evidence",
    ),
    [
        (
            ConnectedRoute(
                "active_proxy",
                "esphome",
                "esphome_scanner_binding",
                proxy_id="private proxy",
            ),
            "verified",
            "active_proxy",
            "esphome",
            "esphome_scanner_binding",
        ),
        (ConnectedRoute(), "unverified", "unverified", "unknown", "missing_tracking"),
    ],
)
async def test_native_downloads_during_session_recovery(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    settings_frame: bytes,
    next_route: ConnectedRoute,
    expected_state: str,
    expected_route: str,
    expected_backend: str,
    expected_evidence: str,
) -> None:
    """Drive real setup, notification, maintenance and recovery with fake transports."""
    del enable_custom_integrations
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    clock = monotonic()
    run_clock = False

    class DroppedTransport(AutoStatusClient):
        async def disconnect(self) -> None:
            cleanup_started.set()
            await release_cleanup.wait()
            await super().disconnect()

    first = DroppedTransport(status_frame, fail_maintenance_requests=1)
    replacement = AutoStatusClient(status_frame)
    local = ConnectedRoute(
        "local_adapter", "bluez", "bluez_device_path", "private adapter"
    )
    transports = iter((first, replacement))

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        del args, kwargs
        return next(transports)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module,
        "connected_route",
        lambda transport: local if transport is first else next_route,
    )
    monkeypatch.setattr(
        client_module.AllpowersBLEClient,
        "_loop_time",
        lambda _client: monotonic() if run_clock else clock,
    )
    monkeypatch.setattr(
        client_module.AllpowersBLEClient,
        "_unexpected_task_recovery_delay",
        lambda _client, _count: 0.0,
    )
    entry = _make_entry(ADDRESS, title="R600", minor_version=CONFIG_ENTRY_MINOR_VERSION)
    entry.add_to_hass(hass)
    unloaded = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert unloaded["runtime"] == {"available": False}
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = entry.runtime_data.client
    try:
        await hass.async_block_till_done()
        (device,) = dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        initial = await _download_both(hass, entry, device)
        assert initial["runtime"]["session"] == {
            "generation": 1,
            "logical_connected": True,
            "transport_connected": True,
            "status_notifications_in_session": 1,
        }
        assert initial["runtime"]["route"] == {
            "state": "verified",
            "observed_route": "local_adapter",
            "backend_kind": "bluez",
            "evidence": "bluez_device_path",
        }
        assert initial["runtime"]["telemetry"]["settings"] == {
            "state": "absent",
            "age_s": None,
        }

        ((advertisement_callback, _),) = bluetooth_callbacks
        advertisement_callback(
            SimpleNamespace(name="ALLPOWERS R600", rssi=-50), object()
        )
        _emit_fake_callback(first, settings_frame)
        start = clock
        clock = start + 1.23
        current_snapshot = client.snapshot()
        tasks = asyncio.all_tasks()
        writes = list(first.writes)
        registered = bluetooth_callbacks.copy()
        fresh = await _download_both(hass, entry, device)
        assert client.snapshot() == current_snapshot
        assert first.writes == writes
        assert writes == [client_module.encode_status_request()]
        assert asyncio.all_tasks() == tasks
        assert bluetooth_callbacks == registered
        assert fresh["runtime"]["telemetry"] == {
            "status": {"state": "current_session_fresh", "age_s": 1.2},
            "settings": {"state": "current_session_fresh", "age_s": 1.2},
        }
        assert fresh["model_support"]["model"] == "R600"
        assert fresh["model_support"]["profile"] == "r600-hw-0.3"
        assert fresh["runtime"]["pending_operation"] is False
        assert fresh["protocol"]["safety"] == initial["protocol"]["safety"]
        assert "authorized" not in json.dumps(fresh["runtime"])
        assert "can_write" not in json.dumps(fresh["runtime"])

        clock = start + 1500
        stale = await _download_both(hass, entry, device)
        assert stale["runtime"]["telemetry"]["status"] == {
            "state": "current_session_stale",
            "age_s": 1500.0,
        }
        assert stale["runtime"]["telemetry"]["settings"] == {
            "state": "current_session_stale",
            "age_s": 1500.0,
        }
        with monkeypatch.context() as dropped_transport:
            dropped_transport.setattr(first, "is_connected", False)
            dropped = await _download_both(hass, entry, device)
        assert dropped["snapshot"]["connected"] is True
        assert dropped["runtime"]["session"]["transport_connected"] is False
        assert dropped["runtime"]["route"]["state"] == "none"
        assert dropped["runtime"]["telemetry"]["status"]["state"] == "historical"
        clock = start + 2
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(cleanup_started.wait(), timeout=3)
        recovering = await _download_both(hass, entry, device)
        assert recovering["runtime"]["session"]["generation"] is None
        assert recovering["runtime"]["route"]["state"] == "none"
        assert recovering["runtime"]["recovery"]["runtime_recovery_in_progress"] is True
        assert recovering["runtime"]["recovery"]["transport_retained"] is True
        assert recovering["runtime"]["telemetry"]["status"]["state"] == "historical"

        run_clock = True
        release_cleanup.set()
        await asyncio.wait_for(replacement.notify_started.wait(), timeout=3)
        await asyncio.wait_for(client._ready_event.wait(), timeout=3)
        clock = monotonic()
        run_clock = False
        reconnected = await _download_both(hass, entry, device)
        assert reconnected["runtime"]["session"]["generation"] == 2
        assert reconnected["runtime"]["session"]["status_notifications_in_session"] == 1
        assert reconnected["runtime"]["route"] == {
            "state": expected_state,
            "observed_route": expected_route,
            "backend_kind": expected_backend,
            "evidence": expected_evidence,
        }
        assert reconnected["runtime"]["telemetry"]["settings"] == {
            "state": "historical",
            "age_s": None,
        }
        assert reconnected["snapshot"]["statistics"]["notifications"] == 3
        assert reconnected["snapshot"]["statistics"]["reconnects"] == 1
        with monkeypatch.context() as replaced_route:
            replaced_route.setattr(client, "_connected_route", (1, local))
            outdated = await _download_both(hass, entry, device)
        assert outdated["runtime"]["route"] == {
            "state": "unverified",
            "observed_route": None,
            "backend_kind": None,
            "evidence": None,
        }
        assert (
            reconnected["runtime"]["recovery"]["functionally_healthy_this_session"]
            is False
        )

        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=3)
        healthy = await _download_both(hass, entry, device)
        assert healthy["runtime"]["recovery"] == {
            "runtime_recovery_in_progress": False,
            "terminal_failure": False,
            "functional_recovery_count": 1,
            "transport_release_pending": False,
            "transport_retained": False,
            "functionally_healthy_this_session": True,
        }

        replacement.fail_maintenance_requests = 1
        replacement.disconnect_failures = 1
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(client._runtime_terminal_event.wait(), timeout=3)
        terminal = await _download_both(hass, entry, device)
        assert terminal["runtime"]["recovery"] == {
            "runtime_recovery_in_progress": False,
            "terminal_failure": True,
            "functional_recovery_count": 1,
            "transport_release_pending": False,
            "transport_retained": True,
            "functionally_healthy_this_session": False,
        }
        assert terminal["runtime"]["route"]["state"] == "none"
        assert terminal["snapshot"]["last_error"] == {"category": "RuntimeError"}
        reason = client.runtime_failure_reason
        assert reason and reason not in json.dumps(terminal)
    finally:
        release_cleanup.set()
        assert await hass.config_entries.async_unload(entry.entry_id)
