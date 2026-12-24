"""Real Home Assistant AP S300 telemetry lifecycle with synthetic GATT frames."""

from __future__ import annotations

from time import monotonic
from typing import Any

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble._config_flow.options import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from custom_components.allpowers_ble.const import DOMAIN, SERVICE_UUID
from custom_components.allpowers_ble.device_client.model_profiles import FallbackProfile
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._client_runtime.client_runtime_probe_support import ProbeClientWithStopNotify
from tests._client_runtime.support import AutoStatusClient
from tests._support.ap_s300_frames import (
    INVALID_EVIDENCE,
    NAME_R600,
    SETTINGS_R600_SIGNATURE,
    STATUS_ACTIVE,
    STATUS_IDLE,
    STATUS_REQUEST,
)
from tests.ha_stubs import FakeCharacteristic, FakeDevice

pytestmark = pytest.mark.homeassistant

ADDRESS = "AA:BB:CC:DD:EE:FF"


def _discovery(name: str = "AP S300 V2.0") -> BluetoothServiceInfoBleak:
    return BluetoothServiceInfoBleak(
        name=name,
        address=ADDRESS,
        rssi=-55,
        manufacturer_data={},
        service_data={},
        service_uuids=[SERVICE_UUID],
        source="test",
        device=BLEDevice(ADDRESS, name, {}),
        advertisement=None,
        connectable=True,
        time=monotonic(),
        tx_power=None,
    )


def _state_for_unique_id(hass: HomeAssistant, unique_id: str) -> Any:
    entity = next(
        row
        for row in er.async_get(hass).entities.values()
        if row.unique_id == unique_id
    )
    return hass.states.get(entity.entity_id)


@pytest.mark.asyncio
async def test_real_s300_setup_telemetry_staleness_and_refresh(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real flow and runtime expose only fresh status from synthetic frames."""
    del enable_custom_integrations
    probe = ProbeClientWithStopNotify([STATUS_ACTIVE])
    runtime = AutoStatusClient(STATUS_ACTIVE)
    transports = [probe, runtime]
    disconnected_callbacks: list[Any] = []

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args
        callback = kwargs.get("disconnected_callback")
        if callback is not None:
            disconnected_callbacks.append(callback)
        return transports.pop(0)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: FakeDevice(),
    )
    monkeypatch.setattr(config_flow, "INITIAL_CONNECT_TIMEOUT", 0.1)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    assert flow["type"] == "form" and flow["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["type"] == "create_entry"
    assert probe.writes == [STATUS_REQUEST]
    assert probe.stop_notify_calls == probe.disconnect_calls == 1

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.state is ConfigEntryState.LOADED
    client = entry.runtime_data.client
    await client.async_wait_ready(timeout=1.0)
    await hass.async_block_till_done()

    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "82"
    assert _state_for_unique_id(hass, f"{ADDRESS}_input_power").state == "60"
    assert _state_for_unique_id(hass, f"{ADDRESS}_output_power").state == "45"
    assert _state_for_unique_id(hass, f"{ADDRESS}_remaining_time").state == "300"
    assert _state_for_unique_id(hass, f"{ADDRESS}_ac_output").state == "on"
    assert _state_for_unique_id(hass, f"{ADDRESS}_dc_output").state == "on"
    assert _state_for_unique_id(hass, f"{ADDRESS}_light_output").state == "off"
    assert (
        _state_for_unique_id(hass, f"{ADDRESS}_hardware_version").state == "unavailable"
    )
    assert (
        _state_for_unique_id(hass, f"{ADDRESS}_firmware_version").state == "unavailable"
    )

    registry = er.async_get(hass)
    entry_entities = [
        row
        for row in registry.entities.values()
        if row.config_entry_id == entry.entry_id
    ]
    assert not any(
        row.entity_id.startswith(("switch.", "select.")) for row in entry_entities
    )
    buttons = {
        row.unique_id.removeprefix(f"{ADDRESS}_")
        for row in entry_entities
        if row.entity_id.startswith("button.")
    }
    assert buttons == {"refresh", "reconnect"}

    previous_status = client.snapshot().status
    errors_before = client.snapshot().statistics.protocol_errors
    assert runtime.notification_callback is not None
    runtime.notification_callback(
        FakeCharacteristic(), bytearray(INVALID_EVIDENCE["bad_checksum"])
    )
    await hass.async_block_till_done()
    assert client.snapshot().status == previous_status
    assert client.snapshot().statistics.protocol_errors > errors_before
    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "82"

    client._status_monotonic -= 31
    client._emit_freshness_change(client._loop_time())
    await hass.async_block_till_done()
    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "unavailable"

    runtime.notification_callback(FakeCharacteristic(), bytearray(STATUS_IDLE))
    await hass.async_block_till_done()
    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "79"

    button_id = next(
        row.entity_id for row in entry_entities if row.unique_id == f"{ADDRESS}_refresh"
    )
    await hass.services.async_call(
        "button", "press", {"entity_id": button_id}, blocking=True
    )
    assert runtime.writes == [STATUS_REQUEST, STATUS_REQUEST]
    assert probe.writes == [STATUS_REQUEST]
    assert disconnected_callbacks

    old_notification_callback = runtime.notification_callback
    assert old_notification_callback is not None
    old_generation = client.active_session_generation
    replacement = AutoStatusClient(STATUS_IDLE)
    transports.append(replacement)
    monkeypatch.setattr(client, "_retry_delay_with_jitter", lambda _delay: 0.0)
    runtime.is_connected = False
    disconnected_callbacks[-1](runtime)
    await client.async_wait_ready(timeout=3.0)
    await hass.async_block_till_done()
    assert client.active_session_generation > old_generation
    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "79"

    old_notification_callback(FakeCharacteristic(), bytearray(STATUS_ACTIVE))
    await hass.async_block_till_done()
    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "79"
    assert runtime.writes == [STATUS_REQUEST, STATUS_REQUEST]
    assert replacement.writes == [STATUS_REQUEST]

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert devices
    assert devices[0].hw_version is None
    assert devices[0].sw_version is None
    assert devices[0].model == "S300"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert runtime.disconnect_calls == 1
    assert replacement.disconnect_calls == 1


@pytest.mark.asyncio
async def test_real_s300_manual_setup_and_identity_conflict_use_runtime_model_support(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The manual HA flow probes and loads an advertised S300 V3.0 candidate."""
    del enable_custom_integrations
    probe = ProbeClientWithStopNotify([STATUS_ACTIVE])
    runtime = AutoStatusClient(STATUS_ACTIVE)
    transports = [probe, runtime]

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return transports.pop(0)

    async def request_scan(_hass: HomeAssistant) -> None:
        return

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: FakeDevice(),
    )
    monkeypatch.setattr(config_flow, "INITIAL_CONNECT_TIMEOUT", 0.1)
    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [_discovery("AP S300 V3.0")] if connectable else [],
    )

    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert flow["type"] == "form" and flow["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["type"] == "create_entry"
    assert result["data"]["device_identity"] == "AP S300 V3.0"
    assert probe.writes == [STATUS_REQUEST]
    assert probe.stop_notify_calls == probe.disconnect_calls == 1

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.source == "user"
    assert entry.state is ConfigEntryState.LOADED
    client = entry.runtime_data.client
    await client.async_wait_ready(timeout=1.0)
    await hass.async_block_till_done()
    assert _state_for_unique_id(hass, f"{ADDRESS}_battery").state == "82"
    assert runtime.writes == [STATUS_REQUEST]

    assert runtime.notification_callback is not None
    runtime.notification_callback(
        FakeCharacteristic(), bytearray(SETTINGS_R600_SIGNATURE)
    )
    runtime.notification_callback(FakeCharacteristic(), bytearray(NAME_R600))
    await hass.async_block_till_done()
    assert client.snapshot().identity_conflicted is True
    assert (
        client._runtime_model_support().profile
        == FallbackProfile.IDENTITY_CONFLICT.value
    )

    options_flow = await hass.config_entries.options.async_init(entry.entry_id)
    schema = options_flow["data_schema"]
    assert schema is not None
    assert SECTION_EXPERIMENTAL_CONTROLS in {
        getattr(key, "schema", key) for key in schema.schema
    }
    experimental_controls = next(
        value
        for key, value in schema.schema.items()
        if getattr(key, "schema", key) == SECTION_EXPERIMENTAL_CONTROLS
    )
    assert {key.schema for key in experimental_controls.schema.schema} == {
        "enable_car_charger"
    }
    result = await hass.config_entries.options.async_configure(
        options_flow["flow_id"],
        {
            SECTION_CONNECTION_HEALTH: {
                "status_interval": 20,
                "stale_timeout": 30,
                "watchdog_timeout": 45,
            },
            SECTION_ADVANCED_TIMING: {
                "reconnect_max_delay": 60,
                "settings_stale_timeout": 600,
                "settings_keepalive": True,
                "settings_keepalive_interval": 540,
            },
            SECTION_EXPERIMENTAL_CONTROLS: {"enable_car_charger": True},
        },
    )
    assert result["type"] == "create_entry"
    assert entry.options["enable_car_charger"] is True
    assert client.snapshot().identity_conflicted is True

    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    with pytest.raises(StateUnavailableError):
        await client.async_set_car_charger(True)
    with pytest.raises(StateUnavailableError):
        await client.async_send_settings_keepalive()
    assert runtime.writes == [STATUS_REQUEST]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
