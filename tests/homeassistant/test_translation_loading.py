"""Real Home Assistant translation loading and config-flow regressions."""

from __future__ import annotations

import json
from pathlib import Path
from time import monotonic
from typing import Any

from bleak.backends.device import BLEDevice
import pytest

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
TRANSLATIONS_DIR = SOURCE_ROOT / "custom_components/allpowers_ble/translations"
LOCALES = tuple(sorted(path.stem for path in TRANSLATIONS_DIR.glob("*.json")))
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
@pytest.mark.parametrize("language", LOCALES)
async def test_real_home_assistant_loads_supported_translation(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    language: str,
) -> None:
    """Load every shipped locale through HA, falling back to English per key."""
    del enable_custom_integrations
    translations = await async_get_translations(hass, language, "config", {DOMAIN})
    locale = json.loads(
        (TRANSLATIONS_DIR / f"{language}.json").read_text(encoding="utf-8")
    )
    locale_errors = locale.get("config", {}).get("error", {})
    for key, english in ERROR_TEXT.items():
        expected = english if language == "en" else locale_errors.get(key, english)
        assert translations[f"component.{DOMAIN}.config.error.{key}"] == expected

    description = translations[f"component.{DOMAIN}.config.step.confirm.description"]
    assert "{name}" in description


def _locale_leaves(language: str) -> dict[tuple[str, ...], str]:
    """Flatten a shipped locale file into translation-key paths."""
    pending: list[tuple[tuple[str, ...], Any]] = [
        ((), json.loads((TRANSLATIONS_DIR / f"{language}.json").read_text("utf-8")))
    ]
    leaves: dict[tuple[str, ...], str] = {}
    while pending:
        path, value = pending.pop()
        if isinstance(value, dict):
            pending.extend(((*path, key), child) for key, child in value.items())
        else:
            leaves[path] = value
    return leaves


ENGLISH_LEAVES = _locale_leaves("en")
CATEGORIES = tuple(sorted({path[0] for path in ENGLISH_LEAVES if len(path) > 1}))
COMMUNITY_LOCALES = tuple(locale for locale in LOCALES if locale not in {"en", "es"})


@pytest.mark.asyncio
@pytest.mark.parametrize("category", CATEGORIES)
@pytest.mark.parametrize("language", COMMUNITY_LOCALES)
async def test_real_home_assistant_falls_back_to_english_per_community_key(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    language: str,
    category: str,
) -> None:
    """Serve each shipped community text, and English for every omitted key."""
    del enable_custom_integrations
    translations = await async_get_translations(hass, language, category, {DOMAIN})
    locale = _locale_leaves(language)
    expected = {
        f"component.{DOMAIN}.{'.'.join(path)}": locale.get(path, english)
        for path, english in ENGLISH_LEAVES.items()
        if path[0] == category
    }

    assert {key: translations.get(key) for key in expected} == expected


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
    error_translation = f"component.{DOMAIN}.config.error.{translation_key}"
    assert translations[error_translation] == ERROR_TEXT[translation_key]
    hass.config_entries.flow.async_abort(result["flow_id"])
