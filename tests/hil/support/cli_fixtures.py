"""Registry fixtures and Home Assistant fakes shared by HIL CLI tests."""

from __future__ import annotations
import argparse
from typing import Any, TypeAlias

from scripts.hil import cli
from scripts.hil.ha_version import minimum_ha_version


# Registry rows stay heterogeneous so tests exercise runtime validation of API data.
# Home Assistant responses are deliberately validated at runtime by the CLI.
APIObject: TypeAlias = dict[str, Any]
RegistryData: TypeAlias = tuple[list[APIObject], list[APIObject], list[APIObject]]


def build_allpowers_registry() -> RegistryData:
    """Return fresh realistic registry data; IDs stay in memory."""
    devices: list[dict[str, Any]] = [
        {
            "id": "secret-device-id-012345",
            "config_entry_id": "secret-entry-1",
            "identifiers": [["allpowers_ble", "AA:BB:CC:DD:EE:FF"]],
            "connections": [["bluetooth", "AA:BB:CC:DD:EE:FF"]],
            "model": "R600",
            "name": "My very private power station",
            "hw_version": "0.3",
            "sw_version": "0.2",
        },
        {
            "id": "foreign-device-id",
            "config_entry_id": "some-other-entry",
            "identifiers": [["esphome", "abc"]],
            "model": "R600",
        },
    ]
    entities: list[dict[str, Any]] = [
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "sensor.my_name_battery",
            "unique_id": "AA:BB:CC:DD:EE:FF_battery",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "sensor.my_name_hardware_version",
            "unique_id": "AA:BB:CC:DD:EE:FF_hardware_version",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "sensor.my_name_firmware_version",
            "unique_id": "AA:BB:CC:DD:EE:FF_firmware_version",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "binary_sensor.my_name_connected",
            "unique_id": "AA:BB:CC:DD:EE:FF_connected",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "binary_sensor.my_name_telemetry_available",
            "unique_id": "AA:BB:CC:DD:EE:FF_telemetry_available",
            "disabled_by": None,
        },
        {
            "device_id": "foreign-device-id",
            "platform": "esphome",
            "entity_id": "sensor.foreign_battery",
            "unique_id": "abc_battery",
        },
    ]
    entries: list[dict[str, Any]] = [
        {"entry_id": "secret-entry-1", "domain": "allpowers_ble", "state": "loaded"}
    ]
    return entities, devices, entries


class FakeHA:
    def __init__(self, data: RegistryData) -> None:
        self.entities, self.devices, self.entries = data
        self.calls: list[tuple[str, ...]] = []
        self.state_overrides: dict[str, str] = {}
        self.scanners: dict[str, int] | None = None

    def scanner_candidates(self) -> dict[str, int] | None:
        self.calls.append(("ws", "bluetooth_scanner_candidates"))
        return self.scanners

    def config(self) -> dict[str, str | float]:
        self.calls.append(("get", "/api/config"))
        return {
            "version": minimum_ha_version(),
            "latitude": 39.4699,
            "longitude": -0.3763,
            "location_name": "My House",
            "time_zone": "Europe/Madrid",
        }

    def discovery(
        self,
    ) -> tuple[
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, str],
        list[dict[str, Any]],
    ]:
        self.calls.append(("ws", "registry"))
        return self.entities, self.devices, {"version": "0.3.0"}, self.entries

    def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
        self.calls.append(("ws", "hil_capabilities", entry_id))
        return {
            "schema_version": 1,
            "model": "R600",
            "profile": "r600-hw-0.3",
            "classification": "verified",
            "verified": True,
            "identity_conflicted": False,
            "hardware_revision": "0.3",
            "raw_hardware_revision": 3,
            "firmware_revision": "0.2",
            "raw_firmware_revision": 2,
            "capabilities": {
                "read_telemetry": True,
                "write_output_controls": True,
                "write_settings_controls": True,
                "write_settings_keepalive": True,
                "car_charger_enabled": False,
            },
            "connected": True,
            "status_fresh": True,
            "settings_fresh": True,
            "session_generation": 3,
            "pending_transaction": False,
        }

    def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
        self.calls.append(("control", key, entity_id))
        return {"available": True, "state": "off", "options": []}

    def entity_state(self, entity_id: str) -> dict[str, Any] | None:
        self.calls.append(("get", entity_id))
        if entity_id in self.state_overrides:
            return {"state": self.state_overrides[entity_id]}
        if entity_id.endswith("_connected"):
            return {"state": "on"}
        if entity_id.endswith("_telemetry_available"):
            return {"state": "on"}
        if entity_id.endswith("_battery"):
            return {"state": "76", "attributes": {"secret": "10.0.0.100"}}
        if entity_id.endswith("_hardware_version"):
            return {"state": "0.3"}
        if entity_id.endswith("_firmware_version"):
            return {"state": "0.2"}
        return None


def make_args(*argv: str) -> argparse.Namespace:
    return cli.make_parser().parse_args(list(argv))
