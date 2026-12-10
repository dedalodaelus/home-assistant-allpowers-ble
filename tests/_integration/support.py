"""Shared fake Home Assistant and config-entry helpers for integrations."""

from __future__ import annotations

from typing import Any

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.ha_stubs import ConfigEntry
from tests.helpers import ADDRESS, FakeHass


def _fake_hass() -> Any:
    """Return the mutable test HA stand-in at the integration boundary."""
    return FakeHass()


def make_entry() -> ConfigEntry[Any]:
    return ConfigEntry(
        title="ALLPOWERS R600 AABB",
        data={
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            "device_identity": "ALLPOWERS R600",
        },
        options=ConnectionOptions().as_dict(),
        version=1,
        minor_version=2,
    )
