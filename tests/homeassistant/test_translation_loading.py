"""Real Home Assistant translation loading and config-flow regressions."""

from __future__ import annotations

import json
from pathlib import Path
from time import monotonic
from typing import Any

from bleak.backends.device import BLEDevice
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble.const import DOMAIN, SERVICE_UUID
from custom_components.allpowers_ble.device_client.models import (
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
)

pytestmark = pytest.mark.homeassistant

ADDRESS = "AA:BB:CC:DD:EE:FF"
SOURCE_ROOT = Path(__file__).resolve().parents[2]
ERROR_TEXT = {
    "connect_timeout": (
        "Connection setup exceeded the probe timeout before a BLE session "
        "could be established."
    ),
    "gatt_unavailable": (
        "The device connected but the required ALLPOWERS GATT service or "
        "characteristics were unavailable."
    ),
    "notify_failed": (
        "The device connected but notification setup failed before telemetry "
        "could be validated."
    ),
}


def _discovery() -> BluetoothServiceInfoBleak:
    return BluetoothServiceInfoBleak(
        name="ALLPOWERS R600",
        address=ADDRESS,
        rssi=-55,
        manufacturer_data={},
        service_data={},
        service_uuids=[SERVICE_UUID],
        source="test",
        device=BLEDevice(ADDRESS, "ALLPOWERS R600", {}),
        advertisement=None,
        connectable=True,
        time=monotonic(),
        tx_power=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ("en", "es"))
async def test_real_home_assistant_loads_supported_translation(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    language: str,
) -> None:
    """Load both locale trees through Home Assistant's translation loader."""
    del enable_custom_integrations
    translations = await async_get_translations(hass, language, "config", {DOMAIN})
    keys = {key: f"component.{DOMAIN}.config.error.{key}" for key in ERROR_TEXT}
    for translation_key in keys.values():
        assert isinstance(translations.get(translation_key), str)
        assert translations[translation_key]

    if language == "en":
        for key, expected in ERROR_TEXT.items():
            assert translations[keys[key]] == expected
    else:
        spanish = json.loads(
            (
                SOURCE_ROOT / "custom_components/allpowers_ble/translations/es.json"
            ).read_text(encoding="utf-8")
        )
        for key in ERROR_TEXT:
            assert translations[keys[key]] == spanish["config"]["error"][key]

    description = translations[f"component.{DOMAIN}.config.step.confirm.description"]
    assert "{name}" in description


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "translation_key"),
    (
        (ProbeConnectionTimeoutError, "connect_timeout"),
        (ProbeGattValidationError, "gatt_unavailable"),
        (ProbeNotificationSetupError, "notify_failed"),
    ),
)
async def test_config_flow_probe_errors_have_loaded_english_translations(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
    translation_key: str,
) -> None:
    """Retain config-flow error identifiers and their real HA translations."""
    del enable_custom_integrations

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [_discovery()],
    )

    async def fail_probe(*_args: Any, **_kwargs: Any) -> None:
        raise error_type("test probe failure")

    monkeypatch.setattr(config_flow, "async_probe_device", fail_probe)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
    )
    assert result["type"] == "form"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": translation_key}

    translations = await async_get_translations(hass, "en", "config", {DOMAIN})
    assert f"component.{DOMAIN}.config.error.{translation_key}" in translations
    hass.config_entries.flow.async_abort(result["flow_id"])

    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
