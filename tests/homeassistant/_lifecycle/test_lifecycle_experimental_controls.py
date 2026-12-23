"""Real HA options and switch lifecycle tests for experimental output consent."""

from __future__ import annotations

from dataclasses import replace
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
    _keys_for_address,
    _make_entry,
)
from tests.helpers import settings, snapshot

pytestmark = pytest.mark.homeassistant

SCOPE = "ap-r1500-lite/hw-0.1/fw-0.6/v1"


def _payload(*, ac: bool, dc: bool, acknowledge: bool) -> dict[str, dict[str, Any]]:
    return {
        SECTION_CONNECTION_HEALTH: {
            "status_interval": 20,
            "stale_timeout": 31,
            "watchdog_timeout": 45,
        },
        SECTION_ADVANCED_TIMING: {
            "reconnect_max_delay": 60,
            "settings_stale_timeout": 600,
            "settings_keepalive": False,
            "settings_keepalive_interval": 540,
        },
        SECTION_EXPERIMENTAL_CONTROLS: {
            "enable_car_charger": False,
            "enable_experimental_ac_output": ac,
            "enable_experimental_dc_output": dc,
            "acknowledge_experimental_risk": acknowledge,
        },
    }


@pytest.mark.asyncio
async def test_real_options_flow_persists_independent_scope_and_adds_switch_live(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    state = replace(
        snapshot(
            settings_data=settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.6",
                raw_firmware_version=0x06,
            )
        ),
        model_identity="AP R1500 LITE",
        advertised_name="AP R1500 LITE",
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )
    monkeypatch.setattr(StatefulFakeClient, "default_state", state)
    monkeypatch.setattr(StatefulFakeClient, "instances", [])
    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="AP R1500 LITE EEFF",
        device_identity="AP R1500 LITE",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = StatefulFakeClient.instances[0]
    assert _keys_for_address(hass, "AA:BB:CC:DD:EE:FF") >= {
        "ac_output",
        "dc_output",
    }

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=False)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_risk_not_acknowledged"}
    assert entry.options["experimental_ac_output_scope"] is None

    wrong_firmware_state = replace(
        state,
        settings=settings(
            hardware_version="0.1",
            raw_hardware_version=0x01,
            firmware_version="0.5",
            raw_firmware_version=0x05,
        ),
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )
    client.set_snapshot(wrong_firmware_state)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_control_not_eligible"}

    client.set_snapshot(state)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert str(entry.options.get("experimental_ac_output_scope")) == SCOPE
    switch_ids = hass.states.async_entity_ids("switch")
    assert "switch.ap_r1500_lite_eeff_ac_output" in switch_ids
    assert "switch.ap_r1500_lite_eeff_dc_output" not in switch_ids
    assert StatefulFakeClient.instances == [client]
    assert not client.stopped
    assert sum(name == "apply_options" for name, _ in client.calls) == 1

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reloaded_client = StatefulFakeClient.instances[-1]
    assert reloaded_client is not client
    assert not any(name in {"set_ac", "set_dc"} for name, _ in reloaded_client.calls)
    assert str(entry.options.get("experimental_ac_output_scope")) == SCOPE
    assert "switch.ap_r1500_lite_eeff_ac_output" in hass.states.async_entity_ids(
        "switch"
    )
    assert "switch.ap_r1500_lite_eeff_dc_output" not in hass.states.async_entity_ids(
        "switch"
    )

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
