"""HA-independent validation of the device GATT service and characteristics."""

from __future__ import annotations

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from .const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from .device_client_models import UnsupportedDeviceError


def required_characteristics(
    client: BleakClient,
) -> tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]:
    """Validate characteristic ownership and supported operations before I/O."""
    services = client.services
    service = services.get_service(SERVICE_UUID)
    if service is None:
        raise UnsupportedDeviceError(f"Required service {SERVICE_UUID} is missing")
    notify_characteristic = service.get_characteristic(NOTIFY_UUID)
    write_characteristic = service.get_characteristic(WRITE_UUID)
    if notify_characteristic is None or write_characteristic is None:
        raise UnsupportedDeviceError(
            f"Required characteristics {NOTIFY_UUID} and {WRITE_UUID} are missing"
        )
    if not {"notify", "indicate"}.intersection(notify_characteristic.properties):
        raise UnsupportedDeviceError(
            f"Required characteristic {NOTIFY_UUID} must support notify or indicate"
        )
    write_with_response(write_characteristic)
    return notify_characteristic, write_characteristic


def write_with_response(characteristic: BleakGATTCharacteristic) -> bool:
    """Select a supported write mode, preferring acknowledged writes."""
    properties = characteristic.properties
    if "write" in properties:
        return True
    if "write-without-response" in properties:
        return False
    raise UnsupportedDeviceError(
        f"Required characteristic {WRITE_UUID} must support write or "
        "write-without-response"
    )


_required_characteristics = required_characteristics
_write_with_response = write_with_response
