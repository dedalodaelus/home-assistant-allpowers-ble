"""Real HA options and switch lifecycle tests for experimental output consent."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble._config_flow.options import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _keys_for_address,
    _make_entry,
)
from tests.ha_stubs import FakeCharacteristic
from tests.helpers import settings, snapshot, status
from tests._support.r1500_station import R1500Station

pytestmark = pytest.mark.homeassistant

SCOPE = "ap-r1500-lite/hw-0.1/fw-0.6/v1"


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
            "settings_keepalive": False,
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
async def test_real_options_flow_persists_independent_scope_and_adds_switch_live(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    state = replace(
        snapshot(
            settings_data=settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.6",
                raw_firmware_version=0x06,
            )
        ),
        model_identity="AP R1500 LITE",
        advertised_name="AP R1500 LITE",
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )
    monkeypatch.setattr(StatefulFakeClient, "default_state", state)
    monkeypatch.setattr(StatefulFakeClient, "instances", [])
    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="AP R1500 LITE EEFF",
        device_identity="AP R1500 LITE",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = StatefulFakeClient.instances[0]
    assert _keys_for_address(hass, "AA:BB:CC:DD:EE:FF") >= {
        "ac_output",
        "dc_output",
    }

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=False)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_risk_not_acknowledged"}
    assert entry.options["experimental_ac_output_scope"] is None

    wrong_firmware_state = replace(
        state,
        settings=settings(
            hardware_version="0.1",
            raw_hardware_version=0x01,
            firmware_version="0.5",
            raw_firmware_version=0x05,
        ),
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )
    client.set_snapshot(wrong_firmware_state)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_control_not_eligible"}

    client.set_snapshot(state)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert str(entry.options.get("experimental_ac_output_scope")) == SCOPE
    switch_ids = hass.states.async_entity_ids("switch")
    assert "switch.ap_r1500_lite_eeff_ac_output" in switch_ids
    assert "switch.ap_r1500_lite_eeff_dc_output" not in switch_ids
    assert StatefulFakeClient.instances == [client]
    assert not client.stopped
    assert sum(name == "apply_options" for name, _ in client.calls) == 1

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_live_opt_out_blocks_real_client_service_and_reconnect(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """The HA options path revokes writes at the real-client GATT boundary."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    real_client_type = client_module.AllpowersBLEClient
    clients: list[AllpowersBLEClient] = []
    stations: list[R1500Station] = []

    def create_client(**kwargs: Any) -> AllpowersBLEClient:
        client = real_client_type(**kwargs)
        station = R1500Station()

        async def start() -> None:
            client._activate_session_generation()
            client._client = cast(BleakClient, station)
            client._write_characteristic = cast(
                BleakGATTCharacteristic, FakeCharacteristic()
            )
            client._connected = True
            client._disconnect_event.clear()
            now = client._loop_time()
            client._status = status(
                dc_enabled=False,
                ac_enabled=False,
                light_enabled=True,
                raw_flags=0x10,
            )
            client._status_monotonic = now
            client._settings = settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.6",
                raw_firmware_version=0x06,
            )
            client._settings_monotonic = now
            client._session_hardware_revision = ("0.1", 0x01)
            client._ready_event.set()
            client._emit_update()

        monkeypatch.setattr(client, "async_start", start)
        monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
        clients.append(client)
        stations.append(station)
        return client

    monkeypatch.setattr(client_module, "AllpowersBLEClient", create_client)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="AP R1500 LITE EEFF",
        device_identity="AP R1500 LITE",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = clients[0]
    station = stations[0]
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert entity_id is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] == SCOPE
    entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert entity_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]
    assert station.outputs == 0x22

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=False, dc=False, acknowledge=False)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] is None
    revoked_state = hass.states.get(entity_id)
    assert revoked_state is not None and revoked_state.state == "unavailable"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(False)
    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]
    assert station.outputs == 0x22

    # A fresh same-revision GATT session cannot restore revoked consent.
    from custom_components.allpowers_ble.device_client.session import (
        _invalidate_runtime_session,
    )

    _invalidate_runtime_session(client)
    client._activate_session_generation()
    client._client = cast(BleakClient, station)
    client._write_characteristic = cast(BleakGATTCharacteristic, FakeCharacteristic())
    client._connected = True
    client._disconnect_event.clear()
    now = client._loop_time()
    client._status = status(
        dc_enabled=False,
        ac_enabled=True,
        light_enabled=True,
        raw_flags=0x12,
    )
    client._status_monotonic = now
    client._settings = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    client._settings_monotonic = now
    client._session_hardware_revision = ("0.1", 0x01)
    client._ready_event.set()
    client._emit_update()
    await hass.async_block_till_done()
    reconnect_state = hass.states.get(entity_id)
    assert reconnect_state is not None and reconnect_state.state == "unavailable"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(False)
    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reloaded_client = StatefulFakeClient.instances[-1]
    assert reloaded_client is not client
    assert not any(name in {"set_ac", "set_dc"} for name, _ in reloaded_client.calls)
    assert str(entry.options.get("experimental_ac_output_scope")) == SCOPE
    assert "switch.ap_r1500_lite_eeff_ac_output" in hass.states.async_entity_ids(
        "switch"
    )
    assert "switch.ap_r1500_lite_eeff_dc_output" not in hass.states.async_entity_ids(
        "switch"
    )

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
