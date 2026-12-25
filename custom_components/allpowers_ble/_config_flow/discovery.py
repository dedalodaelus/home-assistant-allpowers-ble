"""Bluetooth discovery display and service matching helpers."""

from __future__ import annotations

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak

from ..const import SERVICE_UUID


def _matches_device(discovery_info: BluetoothServiceInfoBleak) -> bool:
    name = (discovery_info.name or "").upper()
    service_uuids = {uuid.lower() for uuid in discovery_info.service_uuids}
    return (
        name.startswith("R600")
        or name.startswith("VOLIX P1800")
        or name.startswith("AP R")
        or name.startswith("AP S")
        or name.startswith("ALLPOWERS")
        or SERVICE_UUID in service_uuids
    )


def _display_name(discovery_info: BluetoothServiceInfoBleak) -> str:
    name = discovery_info.name or "ALLPOWERS"
    return f"{name} ({discovery_info.address.upper()})"


def _entry_title(discovery_info: BluetoothServiceInfoBleak) -> str:
    name = discovery_info.name or "ALLPOWERS"
    compact = discovery_info.address.replace(":", "").replace("-", "")
    return f"{name} {compact[-4:].upper()}"
