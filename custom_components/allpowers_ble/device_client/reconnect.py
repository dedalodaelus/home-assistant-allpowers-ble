"""Retry opportunities derived from Home Assistant's selected BLE route."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice
    from .core import AllpowersDeviceClient


RetryRoute = tuple[str, str] | None


def _retry_route_key(device: BLEDevice | None) -> RetryRoute:
    """Return a stable identity for the selected adapter or proxy route."""
    if device is None:
        return None

    details = getattr(device, "details", None)
    if isinstance(details, Mapping):
        path = details.get("path")
        if isinstance(path, str) and path:
            return ("path", path)
        source = details.get("source")
        if isinstance(source, str) and source:
            return ("source", source)

    address = getattr(device, "address", None)
    if isinstance(address, str) and address:
        return ("address", address.upper())
    return None


def observe_retry_route(
    owner: AllpowersDeviceClient,
    device: BLEDevice | None,
    *,
    allow_early_retry: bool,
) -> bool:
    """Wake reconnect only when a new eligible route becomes selected."""
    route_key = _retry_route_key(device)
    if route_key == owner._retry_route_key:
        return False

    owner._retry_route_key = route_key
    if route_key is None or not allow_early_retry:
        return False

    owner._retry_route_generation += 1
    owner._advertisement_event.set()
    return True
