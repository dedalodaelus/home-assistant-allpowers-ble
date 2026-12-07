"""Config-flow discovery, probing, and options tests."""

from __future__ import annotations

from typing import Any, cast


from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble.const import (
    SERVICE_UUID,
)
from homeassistant.core import HomeAssistant
from tests.ha_stubs import ConfigEntry as StubConfigEntry

from tests.helpers import ADDRESS, FakeHass


def service_info(
    *,
    name: str = "ALLPOWERS R600",
    address: str = ADDRESS,
    connectable: bool = True,
    service_uuids: list[str] | None = None,
) -> BluetoothServiceInfoBleak:
    """Build a Bluetooth discovery record."""
    return cast(
        BluetoothServiceInfoBleak,
        cast(Any, BluetoothServiceInfoBleak)(
            name=name,
            address=address,
            rssi=-55,
            service_uuids=service_uuids or [SERVICE_UUID],
            connectable=connectable,
        ),
    )


def new_flow() -> config_flow.AllpowersConfigFlow:
    flow = config_flow.AllpowersConfigFlow()
    flow.hass = cast(HomeAssistant, FakeHass())
    flow.context = {}
    return flow


def new_reconfigure_flow(
    entry: ConfigEntry[Any],
    *,
    other_entries: list[ConfigEntry[Any]] | None = None,
) -> config_flow.AllpowersConfigFlow:
    flow = new_flow()
    flow.context = {"source": "reconfigure"}
    flow.__dict__["_reconfigure_entry"] = entry
    cast(FakeHass, flow.hass).config_entries.entries = [
        cast(StubConfigEntry[Any], item) for item in [entry, *(other_entries or [])]
    ]
    return flow


def _config_entry(**values: Any) -> ConfigEntry[Any]:
    """Build the synthetic config-entry object used by HA stubs."""
    return cast(ConfigEntry[Any], cast(Any, ConfigEntry)(**values))
