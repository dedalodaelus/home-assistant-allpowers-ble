"""Client lifecycle and GATT contract tests."""

from __future__ import annotations

import asyncio
from typing import cast

from bleak import BleakClient

import pytest
from bleak.backends.characteristic import BleakGATTCharacteristic

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.ha_stubs import FakeCharacteristic, FakeClient
from tests._client_logic.support import (
    UnsupportedDeviceError,
    _connected_client,
    _gatt_services,
    _status,
    client_module,
)


@pytest.mark.asyncio
async def test_apply_options_updates_snapshot_callback() -> None:
    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.set_update_callback(update)
    options = ConnectionOptions(status_interval=15, stale_timeout=31)

    await client.async_apply_options(options)

    assert client.options == options
    assert callbacks == 1


@pytest.mark.asyncio
async def test_disconnect_client_updates_statistics() -> None:
    client, fake = _connected_client()

    await client._disconnect_client()

    assert fake.disconnect_calls == 1
    assert client.snapshot().connected is False
    assert client.snapshot().statistics.disconnects == 1
    assert client.snapshot().last_disconnected_at is not None


def test_required_characteristics() -> None:
    notify = FakeCharacteristic(("notify",))
    write = FakeCharacteristic(("write-without-response",))
    fake = FakeClient()
    fake.services = _gatt_services(notify, write)
    assert client_module._required_characteristics(cast(BleakClient, fake)) == (
        notify,
        write,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("write_properties", "response"),
    [
        (("write",), True),
        (("write-without-response",), False),
        (("write", "write-without-response"), True),
    ],
)
async def test_status_and_control_writes_use_supported_mode(
    write_properties: tuple[str, ...],
    response: bool,
) -> None:
    client, fake = _connected_client()
    client._write_characteristic = cast(
        BleakGATTCharacteristic, FakeCharacteristic(write_properties)
    )
    client._status = _status()
    now = asyncio.get_running_loop().time()
    client._status_monotonic = now
    client._settings_monotonic = now

    await client.async_request_status()
    await client.async_set_ac(True)

    assert fake.write_responses == [response, response]


def test_required_service_is_enforced() -> None:
    class Services:
        def get_service(self, uuid: str) -> None:
            del uuid
            return None

    fake = FakeClient()
    fake.services = Services()

    with pytest.raises(UnsupportedDeviceError, match="service"):
        client_module._required_characteristics(cast(BleakClient, fake))


def test_required_characteristics_are_enforced() -> None:
    fake = FakeClient()
    fake.services = _gatt_services(None, None)
    with pytest.raises(UnsupportedDeviceError, match="characteristics"):
        client_module._required_characteristics(cast(BleakClient, fake))
