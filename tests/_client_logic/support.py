"""Shared helpers for AllpowersBLEClient logic tests."""

from __future__ import annotations


from collections.abc import Callable
from typing import Any, cast

from time import monotonic
from types import SimpleNamespace


from bleak import BleakClient
from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
    NotConnectedError as NotConnectedError,
    UnsupportedDeviceError as UnsupportedDeviceError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.model_support import ModelSupport

from custom_components.allpowers_ble.protocol import SettingsData, StatusData, WorkMode

from bleak.backends.characteristic import BleakGATTCharacteristic
from tests.ha_stubs import FakeCharacteristic, FakeClient
from tests.helpers import FakeHass
from homeassistant.core import HomeAssistant
from custom_components.allpowers_ble.device_client.decisions.transactions import (
    PendingOutputTransaction,
    PendingSettingsTransaction,
)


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
) -> tuple[AllpowersBLEClient, FakeClient]:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=options or ConnectionOptions(),
    )
    fake = FakeClient()
    client._client = cast(BleakClient, fake)
    client._write_characteristic = cast(BleakGATTCharacteristic, FakeCharacteristic())
    client._connected = True
    client._active_session_generation = 1
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client.__dict__["_schedule_status_refresh"] = lambda: None
    return client, fake


def _fake_home_assistant() -> HomeAssistant:
    """Cast the synthetic HA object only at the production constructor edge."""
    return cast(HomeAssistant, FakeHass())


def _pending_output_transaction(
    client: AllpowersBLEClient,
) -> PendingOutputTransaction | None:
    """Read transaction state after operations that mutate it asynchronously."""
    return client._pending_output_transaction


def _pending_settings_transaction(
    client: AllpowersBLEClient,
) -> PendingSettingsTransaction | None:
    """Read settings transaction state after operations that mutate it."""
    return client._pending_settings_transaction


def _identity_conflicted(client: AllpowersBLEClient) -> bool:
    """Read identity state after an advertisement changes it."""
    return client._identity_conflicted


def _set_pending_model_identity_generation(
    client: AllpowersBLEClient, generation: int
) -> None:
    """Inject session identity generation at the private test state boundary."""
    client._pending_model_identity_generation = generation


def _set_pending_model_identity(client: AllpowersBLEClient, identity: str) -> None:
    """Inject a pending model candidate at the private test state boundary."""
    client._pending_model_identity = identity


def _session_hardware_revision(
    client: AllpowersBLEClient,
) -> tuple[str | None, int | None] | None:
    """Read session revision after session activation."""
    return client._session_hardware_revision


def _last_rssi_publish_time(client: AllpowersBLEClient) -> float | None:
    """Read RSSI publish state after the client updates it."""
    return client._last_rssi_publish_monotonic


def _set_fake_client(client: AllpowersBLEClient, fake: FakeClient) -> None:
    """Inject a fake at the private Bleak transport boundary."""
    client._client = cast(BleakClient, fake)


def _set_loop_time(client: AllpowersBLEClient, clock: Callable[[], float]) -> None:
    """Inject a deterministic clock at the private client test boundary."""
    client.__dict__["_loop_time"] = clock


def _set_schedule_status_refresh(
    client: AllpowersBLEClient, callback: Callable[[], None]
) -> None:
    """Inject refresh scheduling behavior at the client test boundary."""
    client.__dict__["_schedule_status_refresh"] = callback


def _set_runtime_model_support(client: AllpowersBLEClient, support: object) -> None:
    """Inject synthetic model evidence at the client test boundary."""
    client.__dict__["_runtime_model_support"] = lambda: cast(ModelSupport, support)


def _make_fake_disconnected_callback(
    client: AllpowersBLEClient, generation: int
) -> Callable[[FakeClient], None]:
    callback = client._make_disconnected_callback(generation)
    return lambda fake: callback(cast(BleakClient, fake))


def _make_fake_notification_handler(
    client: AllpowersBLEClient, generation: int, fake: FakeClient
) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
    return client._make_notification_handler(generation, cast(BleakClient, fake))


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
