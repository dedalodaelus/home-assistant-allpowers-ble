"""Runtime-checked Bleak aliases installed by the unit-test conftest."""

from __future__ import annotations

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic


def require_bleak_client(client: object) -> BleakClient:
    """Verify the unit-test BleakClient alias before passing a fake to client code."""
    if not isinstance(client, BleakClient):
        raise TypeError("test transport is not the installed BleakClient alias")
    return client


def require_bleak_characteristic(
    characteristic: object,
) -> BleakGATTCharacteristic:
    """Verify the unit-test characteristic alias before invoking GATT callbacks."""
    if not isinstance(characteristic, BleakGATTCharacteristic):
        raise TypeError("test characteristic is not the installed Bleak type alias")
    return characteristic
