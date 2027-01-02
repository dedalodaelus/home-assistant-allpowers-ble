"""Real Home Assistant checks of the automations published in the user guides."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from homeassistant.components import persistent_notification
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.script import Script
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (  # type: ignore[import-untyped]
    async_fire_time_changed,
)

from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.device_client.model_support import ModelFeature
from custom_components.allpowers_ble.device_client.models import AllpowersSnapshot
from tests.helpers import snapshot, status
from tests.homeassistant._lifecycle.support import StatefulFakeClient, _make_entry

pytestmark = [
    pytest.mark.homeassistant,
    pytest.mark.parametrize("guide", ["docs/user-guide.md", "docs/user-guide.es.md"]),
]

ROOT = Path(__file__).resolve().parents[3]
ADDRESS = "AA:BB:CC:DD:EE:FF"
HELPER = "input_button.guide_ac_request"
SECTIONS = {
    "docs/user-guide.md": "## Conservative automation examples",
    "docs/user-guide.es.md": "## Ejemplos de automatización conservadora",
}
CONFIRMED_SECTIONS = {
    "docs/user-guide.md": "## Confirmed actions",
    "docs/user-guide.es.md": "## Acciones confirmadas",
}
STATION_ENTITIES = {
    "binary_sensor.replace_me_telemetry_available": "telemetry_available",
    "sensor.replace_me_battery": "battery",
    "switch.replace_me_ac_output": "ac_output",
    "switch.replace_me_dc_output": "dc_output",
}


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Keep the blueprints written by the automation integration out of the repo."""
    return hass_tmp_config_dir


def _published_yaml(guide: str) -> list[str]:
    """Return the YAML blocks of the automation section, exactly as published."""
    text = (ROOT / guide).read_text(encoding="utf-8")
    section = text.split(f"{SECTIONS[guide]}\n", 1)[1].split("\n## ", 1)[0]
    blocks = [part.split("\n```", 1)[0] for part in section.split("```yaml\n")[1:]]
    assert len(blocks) == 2
    return blocks


def _published_confirmed_yaml(guide: str) -> list[dict[str, Any]]:
    """Return the confirmed-action YAML sequence exactly as published."""
    text = (ROOT / guide).read_text(encoding="utf-8")
    section = text.split(f"{CONFIRMED_SECTIONS[guide]}\n", 1)[1].split("\n## ", 1)[0]
    blocks = [part.split("\n```", 1)[0] for part in section.split("```yaml\n")[1:]]
    assert len(blocks) == 1
    document = yaml.safe_load(blocks[0])
    assert isinstance(document, dict)
    sequence = document.get("sequence")
    assert isinstance(sequence, list)
    return sequence


def _entity_id(hass: HomeAssistant, placeholder: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        placeholder.partition(".")[0],
        DOMAIN,
        f"{ADDRESS}_{STATION_ENTITIES[placeholder]}",
    )
    assert entity_id is not None
    return entity_id


def _state(hass: HomeAssistant, entity_id: str) -> str | None:
    state = hass.states.get(entity_id)
    return None if state is None else state.state


def _ready(*, ac_enabled: bool = False, battery_percent: int = 73) -> AllpowersSnapshot:
    return snapshot(
        status_data=status(ac_enabled=ac_enabled, battery_percent=battery_percent)
    )


def _without_telemetry(*, connected: bool) -> AllpowersSnapshot:
    return replace(snapshot(connected=connected), status=None, status_monotonic=None)


async def _publish(hass: HomeAssistant, value: AllpowersSnapshot) -> None:
    StatefulFakeClient.instances[-1].set_snapshot(value)
    await hass.async_block_till_done()


async def _setup_station(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> str:
    """Set up a station and enable its telemetry diagnostic, as the guide asks."""
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(ADDRESS, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    telemetry = _entity_id(hass, "binary_sensor.replace_me_telemetry_available")
    registry = er.async_get(hass)
    record = registry.async_get(telemetry)
    assert record is not None
    assert record.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert _state(hass, telemetry) is None
    registry.async_update_entity(telemetry, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, telemetry) == "on"
    return entry.entry_id


async def _load_automation(hass: HomeAssistant, published: str) -> None:
    """Load one published block after replacing only its placeholder entity IDs."""
    for placeholder in STATION_ENTITIES:
        published = published.replace(placeholder, _entity_id(hass, placeholder))
    published = published.replace("input_button.replace_me_ac_request", HELPER)
    assert "replace_me" not in published
    assert await async_setup_component(hass, "automation", yaml.safe_load(published))
    await hass.async_block_till_done()
    assert [state.state for state in hass.states.async_all("automation")] == ["on"]


def _ac_calls() -> list[Any]:
    return [
        value
        for client in StatefulFakeClient.instances
        for name, value in client.calls
        if name == "set_ac"
    ]


async def _press(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "input_button", "press", {"entity_id": HELPER}, blocking=True
    )
    await hass.async_block_till_done()


async def test_published_notification_reports_only_sustained_telemetry_loss(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    guide: str,
) -> None:
    """Loss for one minute notifies; brief loss and an unloaded entry do not."""
    del enable_custom_integrations, bluetooth_callbacks
    entry_id = await _setup_station(hass, monkeypatch)
    assert await async_setup_component(hass, "persistent_notification", {})
    await _load_automation(hass, _published_yaml(guide)[0])
    telemetry = _entity_id(hass, "binary_sensor.replace_me_telemetry_available")
    notices: list[Any] = []
    persistent_notification.async_register_callback(
        hass, lambda _update, changed: notices.extend(changed.values())
    )

    async def advance(seconds: int) -> None:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    await _publish(hass, _without_telemetry(connected=True))
    assert _state(hass, telemetry) == "off"
    await advance(30)
    await _publish(hass, _ready())
    await advance(120)
    assert not notices

    await _publish(hass, _without_telemetry(connected=False))
    await advance(61)
    assert len(notices) == 1
    assert notices[0]["title"] and notices[0]["message"]

    await _publish(hass, _ready())
    assert await hass.config_entries.async_unload(entry_id)
    await hass.async_block_till_done()
    assert _state(hass, telemetry) == "unavailable"
    await advance(61)
    assert len(notices) == 1
    assert not _ac_calls()


async def test_published_ac_example_requires_a_press_with_ready_telemetry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    guide: str,
) -> None:
    """Reconnecting never writes; one press while ready submits one command."""
    del enable_custom_integrations, bluetooth_callbacks
    await _setup_station(hass, monkeypatch)
    assert await async_setup_component(
        hass, "input_button", {"input_button": {HELPER.partition(".")[2]: {}}}
    )
    await _load_automation(hass, _published_yaml(guide)[1])
    switch = _entity_id(hass, "switch.replace_me_ac_output")

    async def reconnect() -> None:
        await _publish(hass, _without_telemetry(connected=False))
        await _publish(hass, _without_telemetry(connected=True))

    # Connection before the first telemetry, then both in the same update.
    await reconnect()
    await _publish(hass, _ready())
    await _publish(hass, _without_telemetry(connected=False))
    await _publish(hass, _ready())
    assert _ac_calls() == []

    # A press before the first valid telemetry is discarded, not queued.
    await reconnect()
    await _press(hass)
    await _publish(hass, _ready())
    assert _ac_calls() == []

    for blocked in (_ready(battery_percent=40), _ready(ac_enabled=True)):
        await _publish(hass, blocked)
        await _press(hass)
        assert _ac_calls() == []

    # Submission alone does not change the state; reported telemetry does.
    await _publish(hass, _ready())
    await _press(hass)
    assert _ac_calls() == [True]
    assert _state(hass, switch) == "off"
    await _publish(hass, _ready(ac_enabled=True))
    assert _state(hass, switch) == "on"

    # Neither a later reconnection nor a restored helper replays the request.
    await reconnect()
    await _publish(hass, _ready())
    pressed_at = _state(hass, HELPER)
    assert pressed_at is not None
    hass.states.async_remove(HELPER)
    await hass.async_block_till_done()
    hass.states.async_set(HELPER, pressed_at)
    await hass.async_block_till_done()
    assert _ac_calls() == [True]


async def test_published_confirmed_action_example_runs_in_ha_script_engine(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    guide: str,
) -> None:
    """The bilingual confirmed-action example parses and calls each service."""
    del enable_custom_integrations, bluetooth_callbacks
    await _setup_station(hass, monkeypatch)
    ac_id = _entity_id(hass, "switch.replace_me_ac_output")
    dc_id = _entity_id(hass, "switch.replace_me_dc_output")
    sequence = _published_confirmed_yaml(guide)
    for action in sequence:
        action["target"]["entity_id"] = {
            "switch.replace_me_ac_output": ac_id,
            "switch.replace_me_dc_output": dc_id,
        }[action["target"]["entity_id"]]

    script = Script(hass, sequence, "published confirmed actions", "script")
    result = await script.async_run(context=Context())

    assert result is not None
    assert result.variables["ac_result"][ac_id] == {"outcome": "confirmed"}
    assert result.variables["dc_result"][dc_id] == {"outcome": "confirmed"}
    client = StatefulFakeClient.instances[-1]
    assert client.calls[-2:] == [
        ("execute_confirmed", (ModelFeature.AC_OUTPUT, True)),
        ("execute_confirmed", (ModelFeature.DC_OUTPUT, True)),
    ]
