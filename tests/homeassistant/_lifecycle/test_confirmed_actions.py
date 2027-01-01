"""Real Home Assistant action services use the production BLE client path."""

from __future__ import annotations

from typing import Any

from bleak import BleakClient
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

import custom_components.allpowers_ble.client as client_module
from custom_components.allpowers_ble.const import DOMAIN
from tests._client_runtime.support import Services
from tests._support.r600_station import R600Station
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
async def test_switch_confirm_action_returns_per_entity_observed_outcome(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    del bluetooth_callbacks
    station = R600Station()
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="R600 EEFF",
        minor_version=2,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{address}_ac_output"
    )
    assert entity_id is not None
    result = await hass.services.async_call(
        DOMAIN,
        "set_switch_and_confirm",
        {"entity_id": entity_id, "enabled": True},
        blocking=True,
        return_response=True,
    )

    assert result is not None
    assert result[entity_id] == {"outcome": "confirmed"}
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "on"


@pytest.mark.asyncio
async def test_select_confirm_action_and_standard_switch_keep_distinct_contracts(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station()
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="R600 EEFF",
        minor_version=2,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    select_id = registry.async_get_entity_id("select", DOMAIN, f"{address}_work_mode")
    switch_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert select_id is not None and switch_id is not None
    response = await hass.services.async_call(
        DOMAIN,
        "select_option_and_confirm",
        {"entity_id": select_id, "option": "fast"},
        blocking=True,
        return_response=True,
    )
    assert response is not None
    assert response[select_id] == {"outcome": "confirmed"}
    assert station.received_commands == [bytes.fromhex("a56500b1010202a504d1")]

    station.apply_commands = False
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    assert len(station.received_commands) == 2
    assert station.received_commands[1] == bytes.fromhex("a56500b10101000372")
    assert entry.runtime_data.client.has_pending_transaction is True
