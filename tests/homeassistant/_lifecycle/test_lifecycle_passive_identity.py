"""Real Home Assistant coverage for persisted passive acquisition hints."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.const import (
    CONF_DEVICE_CHANGE,
    CONF_DEVICE_NAME,
    CONF_PASSIVE_ADDRESS,
    DOMAIN,
    SERVICE_UUID,
)
from tests.homeassistant._lifecycle.support import (
    LifecycleFakeGattClient,
    _make_entry,
)
from tests._support.s700_station import status_frame
from tests.ha_stubs import FakeCharacteristic

pytestmark = pytest.mark.homeassistant


class _RecordingGatt(LifecycleFakeGattClient):
    """Record every received frame before the base fake handles it."""

    def __init__(self) -> None:
        super().__init__(status_frame())
        self.frames: list[bytes] = []

    async def start_notify(self, characteristic: Any, callback: Any) -> None:
        del characteristic
        self.notification_callback = callback
        callback(FakeCharacteristic(), bytearray(status_frame()))

    async def write_gatt_char(
        self, characteristic: Any, data: bytes, *, response: bool
    ) -> None:
        self.frames.append(bytes(data))
        await super().write_gatt_char(characteristic, data, response=response)


@pytest.mark.parametrize(
    ("discovery_name", "title", "identity", "expected_frames"),
    [
        ("AP S700 V2.0", "Home", "AP S700 V2.0", []),
        ("ALLPOWERS R600", "Home", "AP S700 V2.0", []),
        ("", "Home", "AP S700 V2.0", []),
        ("", "S700 V2.0", "AP S700 V2.0", []),
        ("AA:BB:CC:DD:EE:FF", "S700 V2.0", "AP S700 V2.0", []),
        (
            "",
            "Home",
            "ALLPOWERS R600",
            [bytes.fromhex("a565b1000106010000000000")],
        ),
    ],
)
@pytest.mark.asyncio
async def test_reconfigure_known_passive_identity_never_sends_probe_request(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    discovery_name: str,
    title: str,
    identity: str,
    expected_frames: list[bytes],
) -> None:
    """Replay the four #670 cases and verify an active R600 control."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    address = "AA:BB:CC:DD:EE:FF"
    gatt = _RecordingGatt()
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: object(),
    )

    async def establish(*_args: Any, **_kwargs: Any) -> _RecordingGatt:
        return gatt

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda *_args, **_kwargs: [
            SimpleNamespace(
                address=address,
                name=discovery_name,
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    entry = _make_entry(
        address,
        title=f"{title} EEFF",
        minor_version=2,
        device_identity=identity,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_ADDRESS: address,
            CONF_DEVICE_NAME: title,
        },
    )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert gatt.frames == expected_frames
    assert entry.data["device_identity"] == identity
    assert gatt.disconnect_calls == 1


@pytest.mark.asyncio
async def test_loaded_passive_entry_uses_subscription_telemetry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """A loaded known S700 receives fresh pushed telemetry without polling."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    address = "AA:BB:CC:DD:EE:FF"
    gatt = _RecordingGatt()
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: object(),
    )

    async def establish(*_args: Any, **_kwargs: Any) -> _RecordingGatt:
        return gatt

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        address,
        title="Home",
        minor_version=2,
        device_identity="AP S700 V2.0",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.client.snapshot().status is not None
    assert gatt.frames == []
    assert CONF_PASSIVE_ADDRESS not in entry.data
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "expected_frames", "expected_hint"),
    [
        ("same_device", [], "11:22:33:44:55:66"),
        (
            "replacement",
            [bytes.fromhex("a565b1000106010000000000")],
            "AA:BB:CC:DD:EE:FF",
        ),
    ],
)
async def test_address_change_scopes_passive_hint_to_confirmed_device(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    expected_frames: list[bytes],
    expected_hint: str,
) -> None:
    """Same-device carries passive mode; replacement retains it at source."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    source = "AA:BB:CC:DD:EE:FF"
    target = "11:22:33:44:55:66"
    gatt = _RecordingGatt()
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: object(),
    )

    async def establish(*_args: Any, **_kwargs: Any) -> _RecordingGatt:
        return gatt

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda *_args, **_kwargs: [
            SimpleNamespace(
                address=target,
                name="",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(
        hass.config_entries, "async_schedule_reload", lambda _entry_id: None
    )
    entry = _make_entry(
        source,
        title="Home EEFF",
        minor_version=2,
        device_identity="AP S700 V2.0",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_ADDRESS: target,
            CONF_DEVICE_NAME: "Home",
            CONF_DEVICE_CHANGE: choice,
        },
    )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert gatt.frames == expected_frames
    assert entry.data[CONF_PASSIVE_ADDRESS] == expected_hint
    assert entry.data["device_identity"] == ""


@pytest.mark.asyncio
async def test_passive_observation_survives_restart_after_identity_conflict(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    """An R600-to-S700 conflict persists passivity and suppresses restart polls."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    address = "AA:BB:CC:DD:EE:FF"
    stations = [_RecordingGatt(), _RecordingGatt()]
    calls = 0
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: object(),
    )

    async def establish(*_args: Any, **_kwargs: Any) -> _RecordingGatt:
        nonlocal calls
        station = stations[calls]
        calls += 1
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(
        address,
        title="R600",
        minor_version=2,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert stations[0].frames == [bytes.fromhex("a565b1000106010000000000")]
    assert stations[0].notification_callback is not None
    stations[0].notification_callback(
        FakeCharacteristic(),
        bytearray(notification_builder(0x35, b"AP S700 V2.0")),
    )
    assert entry.data[CONF_PASSIVE_ADDRESS] == address
    assert entry.data["device_identity_conflict"] is True

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.client.snapshot().status is not None
    assert stations[1].frames == []
    assert entry.data["device_identity_conflict"] is True
    assert stations[1].notification_callback is not None
    stations[1].notification_callback(
        FakeCharacteristic(),
        bytearray(notification_builder(0x35, b"ALLPOWERS R600")),
    )
    assert CONF_PASSIVE_ADDRESS not in entry.data
    await entry.runtime_data.client.async_request_status()
    assert stations[1].frames == [bytes.fromhex("a565b1000106010000000000")]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
