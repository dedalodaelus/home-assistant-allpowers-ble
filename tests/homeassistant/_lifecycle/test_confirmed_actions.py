"""Real Home Assistant action services use the production BLE client path."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from bleak import BleakClient
import pytest
import yaml
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.script import Script
from homeassistant.helpers import entity_registry as er

import custom_components.allpowers_ble.client as client_module
from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.device_client.model_support import ModelFeature
from custom_components.allpowers_ble.device_client.models import CommandReadiness
from custom_components.allpowers_ble.device_client import transactions
from custom_components.allpowers_ble.entity import (
    AllpowersOutputControlEntity,
    AllpowersSettingsControlEntity,
    model_feature_for_entity_key,
)
from tests._client_runtime.support import Services
from tests._support.r600_station import R600Station
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    ("entity_key", "feature"),
    [
        ("ac_output", ModelFeature.AC_OUTPUT),
        ("dc_output", ModelFeature.DC_OUTPUT),
        ("light", ModelFeature.LIGHT_OUTPUT),
        ("eco_mode", ModelFeature.ECO_MODE),
        ("car_charger", ModelFeature.CAR_CHARGER),
    ],
)
def test_confirmed_switch_entity_keys_map_to_their_protocol_features(
    entity_key: str, feature: ModelFeature
) -> None:
    assert model_feature_for_entity_key(entity_key) is feature


async def _setup_r600(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    station: R600Station,
) -> tuple[Any, str, str]:
    """Set up a production BLE client on the R600 fake-GATT transport."""
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="R600 EEFF",
        minor_version=2,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    switch_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    select_id = registry.async_get_entity_id("select", DOMAIN, f"{address}_work_mode")
    assert switch_id is not None and select_id is not None
    return entry, switch_id, select_id


def _confirmed_guide_sequence(guide: str) -> list[dict[str, Any]]:
    """Read the published confirmed-action YAML sequence verbatim."""
    heading = (
        "## Confirmed actions"
        if guide.endswith("user-guide.md")
        else "## Acciones confirmadas"
    )
    section = (
        (ROOT / guide)
        .read_text(encoding="utf-8")
        .split(f"{heading}\n", 1)[1]
        .split("\n## ", 1)[0]
    )
    blocks = [part.split("\n```", 1)[0] for part in section.split("```yaml\n")[1:]]
    assert len(blocks) == 1
    document = yaml.safe_load(blocks[0])
    assert isinstance(document, dict)
    sequence = document.get("sequence")
    assert isinstance(sequence, list)
    return sequence


@pytest.mark.asyncio
async def test_switch_confirm_action_returns_per_entity_observed_outcome(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations
    del bluetooth_callbacks
    station = R600Station()
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="R600 EEFF",
        minor_version=2,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{address}_ac_output"
    )
    assert entity_id is not None
    result = await hass.services.async_call(
        DOMAIN,
        "set_switch_and_confirm",
        {"entity_id": entity_id, "enabled": True},
        blocking=True,
        return_response=True,
    )

    assert result is not None
    assert result[entity_id] == {"outcome": "confirmed"}
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "on"


@pytest.mark.asyncio
async def test_select_confirm_action_and_standard_switch_keep_distinct_contracts(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station()
    station.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> BleakClient:
        del args, kwargs
        return station  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="R600 EEFF",
        minor_version=2,
        device_identity="ALLPOWERS R600",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    select_id = registry.async_get_entity_id("select", DOMAIN, f"{address}_work_mode")
    switch_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert select_id is not None and switch_id is not None
    response = await hass.services.async_call(
        DOMAIN,
        "select_option_and_confirm",
        {"entity_id": select_id, "option": "fast"},
        blocking=True,
        return_response=True,
    )
    assert response is not None
    assert response[select_id] == {"outcome": "confirmed"}
    assert station.received_commands == [bytes.fromhex("a56500b1010202a504d1")]

    station.apply_commands = False
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    assert len(station.received_commands) == 2
    assert station.received_commands[1] == bytes.fromhex("a56500b10101000372")
    assert entry.runtime_data.client.has_pending_transaction is True


@pytest.mark.asyncio
@pytest.mark.parametrize("guide", ["docs/user-guide.md", "docs/user-guide.es.md"])
async def test_confirmed_action_example_from_each_guide_runs_in_real_script_engine(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    guide: str,
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(output_flags=0x00)
    _, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    dc_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, "AA:BB:CC:DD:EE:FF_dc_output"
    )
    assert dc_id is not None
    sequence = _confirmed_guide_sequence(guide)
    for action in sequence:
        placeholder = action["target"]["entity_id"]
        action["target"]["entity_id"] = {
            "switch.replace_me_ac_output": switch_id,
            "switch.replace_me_dc_output": dc_id,
        }[placeholder]

    script = Script(hass, sequence, "published confirmed actions", "script")
    result = await script.async_run(context=Context())

    assert result is not None
    assert result.variables["ac_result"][switch_id] == {"outcome": "confirmed"}
    assert result.variables["dc_result"][dc_id] == {"outcome": "confirmed"}
    assert station.received_commands == [
        bytes.fromhex("a56500b10101000273"),
        bytes.fromhex("a56500b10101000372"),
    ]


@pytest.mark.asyncio
async def test_unavailable_confirmed_target_without_response_stops_real_script(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station()
    entry, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    await entry.runtime_data.client._disconnect_client()
    await hass.async_block_till_done()
    state = hass.states.get(switch_id)
    assert state is not None and state.state == "unavailable"

    continued: list[bool] = []
    hass.services.async_register(
        "test_confirmed_action", "mark", lambda _call: continued.append(True)
    )
    script = Script(
        hass,
        [
            {
                "action": f"{DOMAIN}.set_switch_and_confirm",
                "target": {"entity_id": switch_id},
                "data": {"enabled": True},
            },
            {"action": "test_confirmed_action.mark"},
        ],
        "unavailable confirmed target",
        "script",
    )

    with pytest.raises(Exception, match="requires 'response_variable'"):
        await script.async_run(context=Context())

    assert continued == []
    assert station.received_commands == []


@pytest.mark.asyncio
async def test_public_confirmed_action_translates_rejection_and_uncertain_error(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(apply_commands=False)
    _, switch_id, select_id = await _setup_r600(hass, monkeypatch, station)

    with pytest.raises(HomeAssistantError) as rejected:
        await hass.services.async_call(
            DOMAIN,
            "select_option_and_confirm",
            {"entity_id": select_id, "option": "unsupported"},
            blocking=True,
            return_response=True,
        )
    assert getattr(rejected.value, "translation_key", None) == "command_unsupported"
    assert station.received_commands == []

    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.01)
    with pytest.raises(HomeAssistantError) as uncertain:
        await hass.services.async_call(
            DOMAIN,
            "set_switch_and_confirm",
            {"entity_id": switch_id, "enabled": True},
            blocking=True,
            return_response=True,
        )
    assert getattr(uncertain.value, "translation_key", None) == ("confirmation_timeout")
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]


@pytest.mark.asyncio
async def test_unload_during_confirmed_action_wait_returns_disconnect_error(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(apply_commands=False)
    entry, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    client = entry.runtime_data.client
    call = asyncio.create_task(
        hass.services.async_call(
            DOMAIN,
            "set_switch_and_confirm",
            {"entity_id": switch_id, "enabled": True},
            blocking=True,
            return_response=True,
        )
    )
    await asyncio.wait_for(station.command_received.wait(), timeout=2)

    assert await hass.config_entries.async_unload(entry.entry_id)

    with pytest.raises(HomeAssistantError) as error:
        await asyncio.wait_for(call, 0.2)
    assert getattr(error.value, "translation_key", None) == (
        "confirmation_disconnected"
    )
    assert len(station.received_commands) == 1
    assert client._connection_task is None
    assert client._maintenance_task is None


@pytest.mark.asyncio
async def test_switch_publishes_advisory_command_readiness_attribute(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(apply_commands=False)
    entry, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    dc_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, "AA:BB:CC:DD:EE:FF_dc_output"
    )
    assert dc_id is not None
    assert "command_readiness" in AllpowersOutputControlEntity._unrecorded_attributes
    assert "command_readiness" in AllpowersSettingsControlEntity._unrecorded_attributes

    state = hass.states.get(switch_id)
    assert state is not None
    assert state.attributes["command_readiness"] == "ready"
    dc_state = hass.states.get(dc_id)
    assert dc_state is not None
    assert dc_state.attributes["command_readiness"] == "ready"
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get(switch_id)
    assert state is not None
    assert state.attributes["command_readiness"] == "confirmation_pending"
    assert len(station.received_commands) == 1
    client = entry.runtime_data.client

    def distinct_readiness(control: str) -> CommandReadiness:
        return CommandReadiness(
            control=control,
            group="output",
            ready=control == "dc_output",
            reason=None if control == "dc_output" else "confirmation_pending",
        )

    monkeypatch.setattr(client, "command_readiness", distinct_readiness)
    client._emit_update()
    await hass.async_block_till_done()
    state = hass.states.get(switch_id)
    dc_state = hass.states.get(dc_id)
    assert state is not None and state.attributes["command_readiness"] == (
        "confirmation_pending"
    )
    assert dc_state is not None and dc_state.attributes["command_readiness"] == "ready"
    summary = entry.runtime_data.client.diagnostic_summary()
    assert len(summary.command_readiness) == 8
    assert {item.control for item in summary.command_readiness} == {
        "ac_output",
        "dc_output",
        "light_output",
        "eco_mode",
        "work_mode",
        "eco_timeout",
        "car_charger",
        "settings_keepalive",
    }


@pytest.mark.asyncio
async def test_failed_write_publishes_ambiguous_readiness_attribute(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(fail_after_receive=True)
    station.write_gate = asyncio.Event()
    entry, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    client = entry.runtime_data.client
    pending_update = asyncio.Event()
    observed_readiness: list[str | None] = []
    original_emit_update = client._emit_update

    def observe_update() -> None:
        reason = client.command_readiness("ac_output").reason
        observed_readiness.append(reason)
        if reason == "confirmation_pending":
            pending_update.set()
        original_emit_update()

    monkeypatch.setattr(client, "_emit_update", observe_update)

    call = asyncio.create_task(
        hass.services.async_call(
            "switch", "turn_on", {"entity_id": switch_id}, blocking=True
        )
    )
    await asyncio.wait_for(station.command_received.wait(), timeout=2)
    await asyncio.wait_for(pending_update.wait(), timeout=2)
    station.write_gate.set()

    with pytest.raises(HomeAssistantError):
        await call
    await hass.async_block_till_done()

    state = hass.states.get(switch_id)
    assert state is not None
    assert state.attributes["command_readiness"] == "ambiguous_state"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_confirmation_timeout_publishes_ambiguous_readiness_attribute(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(apply_commands=False)
    entry, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    client = entry.runtime_data.client
    observed_readiness: list[str | None] = []
    pending_update = asyncio.Event()
    original_emit_update = client._emit_update

    def observe_update() -> None:
        reason = client.command_readiness("ac_output").reason
        observed_readiness.append(reason)
        if reason == "confirmation_pending":
            pending_update.set()
        original_emit_update()

    monkeypatch.setattr(client, "_emit_update", observe_update)

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    await asyncio.wait_for(pending_update.wait(), timeout=2)
    pending = client._pending_output_transaction
    assert pending is not None
    transactions._expire_confirmation_deadlines(
        client, pending.confirm_deadline_monotonic + 0.01
    )
    await hass.async_block_till_done()

    assert observed_readiness[-1] == "ambiguous_state"
    state = hass.states.get(switch_id)
    assert state is not None
    assert state.attributes["command_readiness"] == "ambiguous_state"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_confirmation_during_write_publishes_retired_readiness_attribute(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(notify_during_write=True)
    station.write_gate = asyncio.Event()
    entry, switch_id, _ = await _setup_r600(hass, monkeypatch, station)
    client = entry.runtime_data.client
    observed_readiness: list[str | None] = []
    confirmed_update = asyncio.Event()
    original_emit_update = client._emit_update

    def observe_update() -> None:
        reason = client.command_readiness("ac_output").reason
        observed_readiness.append(reason)
        if reason == "confirmation_pending":
            confirmed_update.set()
        original_emit_update()

    monkeypatch.setattr(client, "_emit_update", observe_update)

    call = asyncio.create_task(
        hass.services.async_call(
            "switch", "turn_on", {"entity_id": switch_id}, blocking=True
        )
    )
    await asyncio.wait_for(station.command_received.wait(), timeout=2)
    await asyncio.wait_for(confirmed_update.wait(), timeout=2)
    pending = client._pending_output_transaction
    assert pending is not None and pending.phase.name == "CONFIRMED"
    station.write_gate.set()
    await call
    await hass.async_block_till_done()

    assert observed_readiness[-1] is None
    state = hass.states.get(switch_id)
    assert state is not None
    assert state.attributes["command_readiness"] == "ready"
    assert client._pending_output_transaction is None
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_settings_confirmation_during_write_publishes_entity_state(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    station = R600Station(settings_flags=0xA2, notify_during_write=True)
    station.write_gate = asyncio.Event()
    entry, _, _ = await _setup_r600(hass, monkeypatch, station)
    settings_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, "AA:BB:CC:DD:EE:FF_eco_mode"
    )
    assert settings_id is not None
    client = entry.runtime_data.client
    pending_update = asyncio.Event()
    confirmed_update = asyncio.Event()
    original_emit_update = client._emit_update

    def observe_update() -> None:
        if client.command_readiness("eco_mode").reason == "confirmation_pending":
            pending_update.set()
        transaction = client._pending_settings_transaction
        if transaction is not None and transaction.phase.name == "CONFIRMED":
            confirmed_update.set()
        original_emit_update()

    monkeypatch.setattr(client, "_emit_update", observe_update)
    call = asyncio.create_task(
        hass.services.async_call(
            "switch", "turn_on", {"entity_id": settings_id}, blocking=True
        )
    )
    await asyncio.wait_for(station.command_received.wait(), timeout=2)
    await asyncio.wait_for(pending_update.wait(), timeout=2)
    await asyncio.wait_for(confirmed_update.wait(), timeout=2)

    pending = client._pending_settings_transaction
    assert pending is not None and pending.phase.name == "CONFIRMED"
    state = hass.states.get(settings_id)
    assert state is not None and state.state == "on"
    assert state.attributes["command_readiness"] == "confirmation_pending"

    station.write_gate.set()
    await asyncio.wait_for(call, timeout=2)
    await hass.async_block_till_done()

    state = hass.states.get(settings_id)
    assert state is not None and state.state == "on"
    assert state.attributes["command_readiness"] == "ready"
    assert client._pending_settings_transaction is None
    assert len(station.received_commands) == 1
