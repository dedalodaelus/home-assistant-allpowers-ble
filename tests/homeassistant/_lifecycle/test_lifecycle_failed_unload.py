"""Real Home Assistant regressions for failed platform unloads."""

from __future__ import annotations

import asyncio
from typing import Any

from bleak import BleakClient
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble._config_flow.options import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._client_runtime.support import Services
from tests._support.s700_station import S700Station
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant

SCOPE = "ap-s700-v2.0/hw-unreported/fw-unreported/v1"


def _payload(*, ac: bool) -> dict[str, dict[str, Any]]:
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
            "enable_experimental_dc_output": False,
            "acknowledge_experimental_risk": ac,
        },
    }


async def _assert_ac_write_refused(client: Any) -> None:
    with pytest.raises(StateUnavailableError, match="Write authority was revoked"):
        await client.async_set_ac(True)


@pytest.mark.asyncio
async def test_failed_unload_and_ac_withdrawal_block_surviving_switch(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """A switch retained by Core cannot submit a frame after unload starts."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    station = S700Station(flags=0x08)
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="S700 V2.0 EEFF",
        minor_version=2,
        device_identity="AP S700 V2.0",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, "AA:BB:CC:DD:EE:FF_ac_output"
    )
    assert entity_id is not None
    assert station.writes == []
    client = entry.runtime_data.client
    await client._operation_lock.acquire()
    queued_command = asyncio.create_task(client.async_set_ac(True))
    try:
        await asyncio.sleep(0)
        assert not queued_command.done()

        async def fail_platform_unload(entry_to_unload: Any, platforms: Any) -> bool:
            del entry_to_unload, platforms
            return False

        monkeypatch.setattr(
            hass.config_entries, "async_unload_platforms", fail_platform_unload
        )
        assert not await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data.coordinator
        assert client.write_authority_revoked
        assert coordinator.status_is_fresh
        assert not coordinator.controls_available

        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], _payload(ac=False)
        )
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()
        assert entry.options["experimental_ac_output_scope"] is None
        client._operation_lock.release()
        with pytest.raises(StateUnavailableError, match="Write authority was revoked"):
            await queued_command
        await _assert_ac_write_refused(client)

        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id}, blocking=True
        )

        assert station.writes == []
        entity_state = hass.states.get(entity_id)
        assert entity_state is not None and entity_state.state == "unavailable"
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"{entry.entry_id}_failed_unload"
            )
            is not None
        )

        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], _payload(ac=True)
        )
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()
        assert entry.options["experimental_ac_output_scope"] == SCOPE
    finally:
        if not queued_command.done():
            queued_command.cancel()
        await asyncio.gather(queued_command, return_exceptions=True)
        if client._operation_lock.locked():
            client._operation_lock.release()


@pytest.mark.asyncio
async def test_shutdown_failure_after_platform_removal_keeps_writes_revoked(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """A BLE shutdown exception cannot restore writes after platform removal."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    station = S700Station(flags=0x08)
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="S700 V2.0 EEFF",
        minor_version=2,
        device_identity="AP S700 V2.0",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    client = entry.runtime_data.client
    coordinator = entry.runtime_data.coordinator
    original_shutdown = coordinator.async_shutdown

    async def fail_shutdown() -> None:
        raise RuntimeError("injected BLE shutdown failure")

    monkeypatch.setattr(coordinator, "async_shutdown", fail_shutdown)
    try:
        assert not await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

        assert client.write_authority_revoked
        await _assert_ac_write_refused(client)
        assert station.writes == []
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"{entry.entry_id}_failed_unload"
            )
            is not None
        )
    finally:
        monkeypatch.setattr(coordinator, "async_shutdown", original_shutdown)
        await original_shutdown()
