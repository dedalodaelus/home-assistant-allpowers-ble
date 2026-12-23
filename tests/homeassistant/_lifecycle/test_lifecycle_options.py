"""Real Home Assistant options-flow validation and application tests."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble._config_flow.options import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _make_entry,
)

pytestmark = pytest.mark.homeassistant


def _payload(*, stale_timeout: Any = 31) -> dict[str, dict[str, Any]]:
    return {
        SECTION_CONNECTION_HEALTH: {
            "status_interval": 20,
            "stale_timeout": stale_timeout,
            "watchdog_timeout": 45,
        },
        SECTION_ADVANCED_TIMING: {
            "reconnect_max_delay": 60,
            "settings_stale_timeout": 600,
            "settings_keepalive": False,
            "settings_keepalive_interval": 540,
        },
        SECTION_EXPERIMENTAL_CONTROLS: {"enable_car_charger": False},
    }


@pytest.mark.asyncio
async def test_real_options_flow_rejects_then_applies_without_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = StatefulFakeClient.instances[0]
    original = dict(entry.options)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(stale_timeout=20)
    )
    assert result["type"] == "form"
    assert result["errors"] == {
        "stale_timeout": "stale_timeout_must_exceed_status_interval"
    }
    assert entry.options == original
    assert not any(name == "apply_options" for name, _ in client.calls)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload()
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["stale_timeout"] == 31
    assert sum(name == "apply_options" for name, _ in client.calls) == 1
    assert StatefulFakeClient.instances == [client]
    assert not client.stopped
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_real_options_flow_resubmitting_identical_options_is_a_noop(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = StatefulFakeClient.instances[0]
    original = dict(entry.options)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(stale_timeout=30)
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options == original
    assert not any(name == "apply_options" for name, _ in client.calls)
    assert StatefulFakeClient.instances == [client]
    assert not client.stopped
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_real_options_schema_rejects_out_of_range_before_storage(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = StatefulFakeClient.instances[0]
    original = dict(entry.options)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(Exception, match=".") as raised:
        await hass.config_entries.options.async_configure(
            result["flow_id"], _payload(stale_timeout=301)
        )
    assert type(raised.value).__name__ == "InvalidData"
    assert entry.options == original
    assert not any(name == "apply_options" for name, _ in client.calls)
    assert StatefulFakeClient.instances == [client]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
