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
from custom_components.allpowers_ble.const import (
    CONF_SETTINGS_KEEPALIVE,
    CONF_SETTINGS_KEEPALIVE_INTERVAL,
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


@pytest.mark.asyncio
async def test_real_s300_options_hide_car_charger_and_keep_r600_control(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="AP S300 V2.0 EEFF",
        device_identity="AP S300 V2.0",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    s300_schema = result["data_schema"]
    assert s300_schema is not None
    assert "experimental_controls" not in s300_schema.schema
    advanced_timing = next(
        value
        for key, value in s300_schema.schema.items()
        if getattr(key, "schema", None) == SECTION_ADVANCED_TIMING
    )
    assert {key.schema for key in advanced_timing.schema.schema} == {
        "reconnect_max_delay",
        "settings_stale_timeout",
    }

    keepalive_attempt = _payload()
    keepalive_attempt.pop(SECTION_EXPERIMENTAL_CONTROLS)
    keepalive_attempt[SECTION_ADVANCED_TIMING].pop(CONF_SETTINGS_KEEPALIVE_INTERVAL)
    keepalive_attempt[SECTION_ADVANCED_TIMING][CONF_SETTINGS_KEEPALIVE] = True
    with pytest.raises(Exception, match=".") as raised:
        await hass.config_entries.options.async_configure(
            result["flow_id"], keepalive_attempt
        )
    assert type(raised.value).__name__ == "InvalidData"
    assert entry.options[CONF_SETTINGS_KEEPALIVE] is False

    result = await hass.config_entries.options.async_init(entry.entry_id)
    car_charger_attempt = _payload()
    car_charger_attempt[SECTION_ADVANCED_TIMING].pop(CONF_SETTINGS_KEEPALIVE)
    car_charger_attempt[SECTION_ADVANCED_TIMING].pop(CONF_SETTINGS_KEEPALIVE_INTERVAL)
    car_charger_attempt[SECTION_EXPERIMENTAL_CONTROLS] = {"enable_car_charger": True}
    with pytest.raises(Exception, match=".") as raised:
        await hass.config_entries.options.async_configure(
            result["flow_id"], car_charger_attempt
        )
    assert type(raised.value).__name__ == "InvalidData"
    assert entry.options["enable_car_charger"] is False

    result = await hass.config_entries.options.async_init(entry.entry_id)
    s300_payload = _payload()
    s300_payload.pop(SECTION_EXPERIMENTAL_CONTROLS)
    s300_payload[SECTION_ADVANCED_TIMING].pop(CONF_SETTINGS_KEEPALIVE)
    s300_payload[SECTION_ADVANCED_TIMING].pop(CONF_SETTINGS_KEEPALIVE_INTERVAL)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], s300_payload
    )
    assert result["type"] == "create_entry"
    assert entry.options["stale_timeout"] == 31
    assert entry.options["enable_car_charger"] is False
    assert entry.options[CONF_SETTINGS_KEEPALIVE] is False
    assert entry.options[CONF_SETTINGS_KEEPALIVE_INTERVAL] == 540
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    stored_entry = _make_entry(
        "22:33:44:55:66:77",
        title="AP S300 V2.0 6677",
        device_identity="AP S300 V2.0",
    )
    stored_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        stored_entry,
        options={
            **dict(stored_entry.options),
            CONF_SETTINGS_KEEPALIVE: True,
            CONF_SETTINGS_KEEPALIVE_INTERVAL: 420,
        },
    )
    assert await hass.config_entries.async_setup(stored_entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(stored_entry.entry_id)
    stored_schema = result["data_schema"]
    assert stored_schema is not None
    stored_advanced_timing = next(
        value
        for key, value in stored_schema.schema.items()
        if getattr(key, "schema", None) == SECTION_ADVANCED_TIMING
    )
    assert {key.schema for key in stored_advanced_timing.schema.schema} == {
        "reconnect_max_delay",
        "settings_stale_timeout",
        CONF_SETTINGS_KEEPALIVE,
    }
    withdrawal = _payload()
    withdrawal.pop(SECTION_EXPERIMENTAL_CONTROLS)
    withdrawal[SECTION_ADVANCED_TIMING].pop(CONF_SETTINGS_KEEPALIVE_INTERVAL)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], withdrawal
    )
    assert result["type"] == "create_entry"
    assert stored_entry.options[CONF_SETTINGS_KEEPALIVE] is False
    assert stored_entry.options[CONF_SETTINGS_KEEPALIVE_INTERVAL] == 420
    assert await hass.config_entries.async_unload(stored_entry.entry_id)
    await hass.async_block_till_done()

    r600_entry = _make_entry(
        "11:22:33:44:55:66",
        title="ALLPOWERS R600 5566",
        device_identity="ALLPOWERS R600",
    )
    r600_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(r600_entry.entry_id)
    await hass.async_block_till_done()
    r600_result = await hass.config_entries.options.async_init(r600_entry.entry_id)
    r600_schema = r600_result["data_schema"]
    assert r600_schema is not None
    assert "experimental_controls" in r600_schema.schema
    assert await hass.config_entries.async_unload(r600_entry.entry_id)
    await hass.async_block_till_done()
