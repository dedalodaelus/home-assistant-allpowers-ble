"""Real Home Assistant lifecycle tests for S700 V2.0 experimental controls."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from typing import Any

from bleak import BleakClient
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble._config_flow.options import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from tests._client_runtime.support import Services
from tests._support.s700_station import S700Station
from tests.homeassistant._lifecycle.support import _make_entry
from tests.ha_stubs import FakeCharacteristic

pytestmark = pytest.mark.homeassistant

SCOPE = "ap-s700-v2.0/hw-unreported/fw-unreported/v1"


def _payload(*, ac: bool, dc: bool, acknowledge: bool) -> dict[str, dict[str, Any]]:
    return {
        SECTION_CONNECTION_HEALTH: {
            "status_interval": 20,
            "stale_timeout": 31,
            "watchdog_timeout": 45,
        },
        SECTION_ADVANCED_TIMING: {
            "reconnect_max_delay": 60,
            "settings_stale_timeout": 600,
            "settings_keepalive": True,
            "settings_keepalive_interval": 540,
        },
        SECTION_EXPERIMENTAL_CONTROLS: {
            "enable_car_charger": False,
            "enable_experimental_ac_output": ac,
            "enable_experimental_dc_output": dc,
            "acknowledge_experimental_risk": acknowledge,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["ac", "dc"])
async def test_s700_real_options_and_entity_lifecycle_are_independent(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    feature: str,
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    stations: list[S700Station] = []

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        station = S700Station(flags=0x08)
        station.services = Services()
        stations.append(station)
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="S700 V2.0 EEFF",
        minor_version=2,
        device_identity="AP S700 V2.0",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert coordinator.status_is_fresh
    assert coordinator.data.model_identity == "S700 V2.0"
    assert stations[0].writes == []

    registry = er.async_get(hass)
    ac_entity = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    dc_entity = registry.async_get_entity_id("switch", DOMAIN, f"{address}_dc_output")
    assert ac_entity is None
    assert dc_entity is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        _payload(ac=feature == "ac", dc=feature == "dc", acknowledge=False),
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_risk_not_acknowledged"}
    assert entry.options["experimental_ac_output_scope"] is None
    assert entry.options["experimental_dc_output_scope"] is None

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        _payload(ac=feature == "ac", dc=feature == "dc", acknowledge=True),
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    expected_scope = SCOPE if feature == "ac" else None
    assert entry.options["experimental_ac_output_scope"] == expected_scope
    expected_scope = SCOPE if feature == "dc" else None
    assert entry.options["experimental_dc_output_scope"] == expected_scope

    ac_entity = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    dc_entity = registry.async_get_entity_id("switch", DOMAIN, f"{address}_dc_output")
    assert (ac_entity is not None) is (feature == "ac")
    assert (dc_entity is not None) is (feature == "dc")
    entity_id = ac_entity if feature == "ac" else dc_entity
    assert entity_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    expected = "a56500b10101001263" if feature == "ac" else "a56500b10101001160"
    assert stations[0].writes == [bytes.fromhex(expected)]

    refresh_id = registry.async_get_entity_id("button", DOMAIN, f"{address}_refresh")
    if refresh_id is None:
        refresh_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{address}_refresh_status"
        )
    assert refresh_id is not None
    refresh_state = hass.states.get(refresh_id)
    assert refresh_state is not None and refresh_state.state == "unavailable"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=False, dc=False, acknowledge=False)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] is None
    assert entry.options["experimental_dc_output_scope"] is None
    assert stations[0].writes == [bytes.fromhex(expected)]
    if ac_entity is not None:
        state_after_opt_out = hass.states.get(ac_entity)
        assert state_after_opt_out is not None
        assert state_after_opt_out.state == "unavailable"
    if dc_entity is not None:
        state_after_opt_out = hass.states.get(dc_entity)
        assert state_after_opt_out is not None
        assert state_after_opt_out.state == "unavailable"

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert stations[1].writes == []

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        _payload(ac=feature == "ac", dc=feature == "dc", acknowledge=True),
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert stations[1].writes == [bytes.fromhex(expected)]


@pytest.mark.asyncio
async def test_s700_canonical_identity_survives_reload_and_late_advertisement(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    stations: list[S700Station] = []

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        station = S700Station(flags=0x08)
        station.services = Services()
        stations.append(station)
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="Cabin Power",
        minor_version=2,
        device_identity="S700 V2.0",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator.data.model_identity == "S700 V2.0"
    assert stations[0].writes == []
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator.data.model_identity == "S700 V2.0"
    assert stations[1].writes == []

    callback, _matcher = bluetooth_callbacks[0]
    callback(SimpleNamespace(name="AP S700 V2.0", rssi=-50), object())
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator.data.model_identity == "S700 V2.0"
    assert entry.data["device_identity"] == "S700 V2.0"
    assert stations[1].writes == []


@pytest.mark.asyncio
async def test_s700_real_home_assistant_handles_stale_disconnect_and_recovery(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    stations: list[S700Station] = []
    disconnected_callbacks: list[Any] = []

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args
        station = S700Station(
            flags=0x08,
            emit_initial_status=not stations,
            apply_outputs=False,
        )
        station.services = Services()
        stations.append(station)
        disconnected_callbacks.append(kwargs["disconnected_callback"])
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="S700 V2.0 EEFF",
        minor_version=2,
        device_identity="S700 V2.0",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    client = entry.runtime_data.client
    assert coordinator.status_is_fresh
    assert stations[0].notification_callback is not None

    parser_discards = client.snapshot().statistics.parser_discards
    stations[0].notification_callback(FakeCharacteristic(), bytearray(b"bad"))
    assert client.snapshot().statistics.parser_discards > parser_discards

    client._options = replace(
        client.options,
        status_interval=0.1,
        stale_timeout=0.4,
        watchdog_timeout=0.8,
        reconnect_max_delay=0.1,
    )
    client._status_monotonic = monotonic() - 1
    client._emit_update()
    await hass.async_block_till_done()
    assert not coordinator.status_is_fresh

    client._wake_maintenance_loop()
    async with asyncio.timeout(5):
        while len(stations) < 2 or not stations[1].notify_started.is_set():
            await asyncio.sleep(0.01)
    assert stations[0].writes == []
    assert stations[1].writes == []
    assert not coordinator.status_is_fresh

    await stations[1].disconnect()
    disconnected_callbacks[1](stations[1])
    async with asyncio.timeout(5):
        while len(stations) < 3 or not stations[2].notify_started.is_set():
            await asyncio.sleep(0.01)
    assert stations[2].writes == []
    assert not coordinator.status_is_fresh

    stations[2].emit_status(flags=0x0B)
    await hass.async_block_till_done()
    assert coordinator.status_is_fresh
    generation = client._active_session_generation
    assert generation is not None
    async with asyncio.timeout(5):
        while client._passive_health_marker != (
            generation,
            client._session_status_notification_count,
        ):
            await asyncio.sleep(0.01)
    stations[2].emit_status(flags=0x0B)
    async with asyncio.timeout(5):
        while client.functional_recovery_count == 0:
            await asyncio.sleep(0.01)
    assert coordinator.status_is_fresh
    assert all(not station.writes for station in stations)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []
    assert not stations[2].is_connected
