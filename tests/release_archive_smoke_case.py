"""Standalone pytest case copied by the installed-release smoke runner."""

from __future__ import annotations

from datetime import UTC, datetime
import importlib
import os
from pathlib import Path
import sys
from time import monotonic
from typing import Any

import pytest
import pytest_socket
from pytest_homeassistant.common import MockConfigEntry  # type: ignore[import-untyped]
from homeassistant import loader
from homeassistant.const import PERCENTAGE
from homeassistant.helpers.entity_registry import async_get as async_get_entity_registry
from homeassistant.helpers.translation import async_get_translations


MODULES = (
    "custom_components.allpowers_ble",
    "custom_components.allpowers_ble.client",
    "custom_components.allpowers_ble.coordinator",
    "custom_components.allpowers_ble.device_client.core",
    "custom_components.allpowers_ble.device_client.decisions",
    "custom_components.allpowers_ble.protocol",
    "custom_components.allpowers_ble.hil",
    "custom_components.allpowers_ble.sensor",
)
DOMAIN = "allpowers_ble"
ADDRESS = "AA:BB:CC:DD:EE:FF"


class SmokeClient:
    """Minimal deterministic boundary used to exercise real HA setup/unload."""

    def __init__(
        self,
        *,
        options: Any,
        advertised_name: str,
        device_identity: str,
        **kwargs: Any,
    ) -> None:
        del kwargs
        models = importlib.import_module(
            "custom_components.allpowers_ble.device_client.models"
        )
        protocol = importlib.import_module("custom_components.allpowers_ble.protocol")
        now = monotonic()
        timestamp = datetime.now(UTC)
        self.options = options
        self.callback: Any = None
        self.stopped = False
        self.runtime_failure_reason = None
        self.functional_recovery_count = 0
        self.write_authority_revoked = False
        self._snapshot = models.AllpowersSnapshot(
            connected=True,
            status=protocol.StatusData(
                dc_enabled=True,
                ac_enabled=False,
                light_enabled=True,
                battery_percent=73,
                input_power_w=300,
                output_power_w=150,
                remaining_minutes=120,
                raw_flags=0x13,
            ),
            settings=protocol.SettingsData(
                eco_enabled=True,
                work_mode=protocol.WorkMode.STANDARD,
                car_charger_enabled=False,
                eco_timeout_hours=4,
                hardware_version="0.3",
                firmware_version="3.4",
                raw_flags=0xA3,
                raw_hardware_version=3,
                raw_firmware_version=34,
            ),
            status_monotonic=now,
            settings_monotonic=now,
            last_packet_monotonic=now,
            rssi=-50,
            advertised_name=advertised_name,
            model_identity=device_identity,
            last_connected_at=timestamp,
            last_disconnected_at=None,
            last_packet_at=timestamp,
            last_error=None,
            statistics=models.ConnectionStatistics(),
            session_hardware_version="0.3",
            session_raw_hardware_version=3,
        )

    def set_update_callback(self, callback: Any) -> None:
        self.callback = callback

    def revoke_write_authority(self) -> None:
        if self.write_authority_revoked:
            return
        self.write_authority_revoked = True
        if self.callback is not None:
            self.callback()

    def snapshot(self) -> Any:
        return self._snapshot

    async def async_start(self) -> None:
        return None

    async def async_wait_ready(self, timeout: float) -> None:
        del timeout

    async def async_apply_options(self, options: Any) -> None:
        self.options = options

    async def async_stop(self) -> None:
        self.stopped = True


def _assert_extracted_origins(package_dir: Path) -> None:
    """Reject every loaded integration module outside the extracted package."""
    for name in MODULES:
        module = importlib.import_module(name)
        origin_value = getattr(module, "__file__", None)
        if not isinstance(origin_value, str):
            raise AssertionError(
                f"release archive smoke: module has no file origin: {name}"
            )
        origin = Path(origin_value).resolve()
        if not origin.is_relative_to(package_dir.resolve()):
            raise AssertionError(
                "release archive smoke: module loaded outside extracted integration "
                f"archive: {name} -> {origin}"
            )

    prefix = "custom_components.allpowers_ble"
    for name, module in tuple(sys.modules.items()):
        if name == prefix or name.startswith(f"{prefix}."):
            origin_value = getattr(module, "__file__", None)
            if not isinstance(origin_value, str):
                continue
            origin = Path(origin_value).resolve()
            if not origin.is_relative_to(package_dir.resolve()):
                raise AssertionError(
                    "release archive smoke: module loaded outside extracted "
                    f"integration archive: {name} -> {origin}"
                )


@pytest.mark.asyncio
async def test_installed_archive_setup_entity_and_unload(
    hass: Any,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Load telemetry and unload the integration from the extracted archive."""
    del enable_custom_integrations
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    fallback = os.environ.get("ALLPOWERS_RELEASE_SOURCE_PATH")
    if fallback:
        import custom_components

        source_components = str(Path(fallback) / "custom_components")
        custom_components.__path__ = [
            source_components,
            *(path for path in custom_components.__path__ if path != source_components),
        ]

    package_dir = Path(hass.config.config_dir) / "custom_components" / DOMAIN
    assert package_dir.is_dir(), f"extracted integration missing: {package_dir}"
    _assert_extracted_origins(package_dir)
    assert not (package_dir / "strings.json").exists()
    if not fallback:
        integration = await loader.async_get_integration(hass, DOMAIN)
        assert integration.file_path.resolve() == package_dir.resolve()

    expected_english = {
        "connect_timeout": (
            "Connection setup exceeded the probe timeout before a BLE session "
            "could be established."
        ),
        "gatt_unavailable": (
            "The device connected but the required ALLPOWERS GATT service or "
            "characteristics were unavailable."
        ),
        "notify_failed": (
            "The device connected but notification setup failed before "
            "telemetry could be validated."
        ),
    }
    for language in ("en", "es"):
        translations = await async_get_translations(hass, language, "config", {DOMAIN})
        for key in expected_english:
            value = translations[f"component.{DOMAIN}.config.error.{key}"]
            assert isinstance(value, str) and value
            if language == "en":
                assert value == expected_english[key]
            else:
                assert value != expected_english[key]

    from homeassistant.components import bluetooth

    monkeypatch.setattr(
        bluetooth,
        "async_ble_device_from_address",
        lambda hass, address, connectable: object(),
    )
    monkeypatch.setattr(
        bluetooth,
        "async_register_callback",
        lambda hass, callback, matcher, mode: lambda: None,
    )

    client_module = importlib.import_module("custom_components.allpowers_ble.client")
    monkeypatch.setattr(client_module, "AllpowersBLEClient", SmokeClient)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        version=1,
        minor_version=1,
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = entry.runtime_data.client
    assert callable(client.callback), (
        "setup did not register the client update callback"
    )

    registry = async_get_entity_registry(hass)
    battery_unique_id = f"{ADDRESS}_battery"
    battery_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, battery_unique_id
    )
    assert battery_entity_id is not None, "battery entity is absent from the registry"
    battery_registry_entry = registry.async_get(battery_entity_id)
    assert battery_registry_entry is not None
    assert battery_registry_entry.config_entry_id == entry.entry_id
    battery_state = hass.states.get(battery_entity_id)
    assert battery_state is not None, "battery entity has no active state"
    assert battery_state.state == "73"
    assert battery_state.attributes.get("unit_of_measurement") == PERCENTAGE

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert client.stopped
    assert client.callback is None
    unloaded_battery_state = hass.states.get(battery_entity_id)
    assert (
        unloaded_battery_state is None or unloaded_battery_state.state == "unavailable"
    )
    _assert_extracted_origins(package_dir)
