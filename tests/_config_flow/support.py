"""Config-flow discovery, probing, and options tests."""

from __future__ import annotations

from typing import Any, cast


from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble.const import (
    SERVICE_UUID,
)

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


def new_flow() -> Any:
    flow = config_flow.AllpowersConfigFlow()
    cast(Any, flow).hass = FakeHass()
    flow.context = {}
    return cast(Any, flow)


def new_reconfigure_flow(
    entry: ConfigEntry[Any],
    *,
    other_entries: list[ConfigEntry[Any]] | None = None,
) -> Any:
    flow = new_flow()
    flow.context = {"source": "reconfigure"}
    cast(Any, flow)._reconfigure_entry = entry
    cast(Any, flow.hass.config_entries).entries = [entry, *(other_entries or [])]
    return flow


def _config_entry(**values: Any) -> ConfigEntry[Any]:
    """Build the synthetic config-entry object used by HA stubs."""
    return cast(ConfigEntry[Any], cast(Any, ConfigEntry)(**values))
