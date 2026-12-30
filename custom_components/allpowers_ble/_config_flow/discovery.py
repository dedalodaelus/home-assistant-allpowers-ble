"""Bluetooth discovery display and service matching helpers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak

from ..const import CONF_DEVICE_CHANGE, SERVICE_UUID
from ..device_client.model_support import identify_model


def _candidate_probe_name(
    discovery_name: str | None,
    *,
    address: str,
    current_address: str,
    user_input: dict[str, Any],
    current_name: str,
    stored_identity: str | None,
    rollback: bool = False,
) -> str:
    """Choose a supported profile name when discovery is silent or generic."""
    if discovery_name and identify_model(discovery_name).supported:
        return discovery_name
    if rollback:
        # The stored identity belongs to the replacement, not the source device.
        return "ALLPOWERS"
    same_device = user_input.get(CONF_DEVICE_CHANGE) == "same_device"
    if (
        stored_identity
        and (address == current_address or same_device)
        and identify_model(stored_identity).supported
    ):
        return stored_identity
    candidate_name = discovery_name or current_name
    return (
        "ALLPOWERS"
        if address != current_address
        and (
            user_input.get(CONF_DEVICE_CHANGE) == "replacement"
            or not identify_model(candidate_name).supported
        )
        else candidate_name
    )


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
