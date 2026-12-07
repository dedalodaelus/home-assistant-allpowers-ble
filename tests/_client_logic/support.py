"""Shared helpers for AllpowersBLEClient logic tests."""

from __future__ import annotations


import importlib
from typing import Any, cast

from time import monotonic
from types import SimpleNamespace


from custom_components.allpowers_ble.options import ConnectionOptions

from custom_components.allpowers_ble.protocol import SettingsData, StatusData, WorkMode

from bleak.backends.characteristic import BleakGATTCharacteristic
from tests.ha_stubs import FakeCharacteristic, FakeClient


client_module: Any = importlib.import_module("custom_components.allpowers_ble.client")
AllpowersBLEClient: Any = client_module.AllpowersBLEClient
NotConnectedError: Any = client_module.NotConnectedError
UnsupportedDeviceError: Any = client_module.UnsupportedDeviceError


def _status(**changes: object) -> StatusData:
    values: dict[str, object] = {
        "dc_enabled": False,
        "ac_enabled": False,
        "light_enabled": True,
        "battery_percent": 50,
        "input_power_w": 100,
        "output_power_w": 25,
        "remaining_minutes": 90,
        "raw_flags": 0x10,
    }
    values.update(changes)
    return StatusData(**cast(Any, values))


def _settings(**changes: object) -> SettingsData:
    values: dict[str, object] = {
        "eco_enabled": False,
        "work_mode": WorkMode.MUTE,
        "car_charger_enabled": False,
        "eco_timeout_hours": 2,
        "hardware_version": "0.3",
        "firmware_version": "1.1",
        "raw_flags": 0xA0,
        "raw_hardware_version": 0x03,
        "raw_firmware_version": 0x11,
    }
    values.update(changes)
    return SettingsData(**cast(Any, values))


def _connected_client(
    options: ConnectionOptions | None = None,
) -> tuple[Any, FakeClient]:
    client = AllpowersBLEClient(
        hass=object(),
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=options or ConnectionOptions(),
    )
    fake = FakeClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client._schedule_status_refresh = lambda: None
    return client, fake


def fake_notification_characteristic() -> BleakGATTCharacteristic:
    """Cast the synthetic notification token at the transport boundary."""
    return cast(BleakGATTCharacteristic, FakeCharacteristic())


def _gatt_services(
    notify: FakeCharacteristic | None,
    write: FakeCharacteristic | None,
    *,
    present: bool = True,
) -> SimpleNamespace:
    """Model a GATT service with its own characteristics."""

    service = SimpleNamespace(
        get_characteristic=lambda uuid: {
            client_module.NOTIFY_UUID: notify,
            client_module.WRITE_UUID: write,
        }.get(uuid)
    )
    return SimpleNamespace(
        get_service=lambda uuid: (
            service if present and uuid == client_module.SERVICE_UUID else None
        ),
        get_characteristic=lambda uuid: {
            client_module.NOTIFY_UUID: notify,
            client_module.WRITE_UUID: write,
        }.get(uuid),
    )
