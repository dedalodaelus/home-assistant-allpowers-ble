"""Coordinator and Home Assistant entity adapter tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from time import monotonic
from typing import Any, TypedDict, cast
from collections.abc import Callable

import pytest

from homeassistant.exceptions import HomeAssistantError

from custom_components.allpowers_ble import (
    binary_sensor,
    button,
    number,
    select,
    sensor,
    switch,
)
from custom_components.allpowers_ble import entity as entity_module
from custom_components.allpowers_ble.client import NotConnectedError
from custom_components.allpowers_ble.coordinator import AllpowersConfigEntry
from custom_components.allpowers_ble.device_client.models import AllpowersSnapshot
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.entity import AllpowersEntity
from custom_components.allpowers_ble.protocol import StateUnavailableError, WorkMode

from tests.helpers import (
    ADDRESS,
    configured_entry,
    disconnected_snapshot,
    settings,
    snapshot,
    status,
)

from tests._coordinator_entities.support import assert_command_error


@pytest.mark.asyncio
async def test_entity_setup_and_state_values() -> None:
    entry, _, coordinator, _ = configured_entry()

    sensor_entities: list[Any] = []
    await cast(Any, sensor.async_setup_entry)(
        None, entry, lambda entities: sensor_entities.extend(entities)
    )
    assert len(sensor_entities) == len(sensor.SENSOR_DESCRIPTIONS)
    sensor_values = {
        entity.entity_description.key: entity.native_value for entity in sensor_entities
    }
    assert sensor_values == {
        "battery": 73,
        "input_power": 300,
        "output_power": 150,
        "remaining_time": 120,
        "rssi": -61,
        "hardware_version": "0.3",
        "firmware_version": "3.4",
        "reconnects": 1,
        "parser_discards": 3,
        "protocol_errors": 1,
        "watchdog_resets": 1,
    }
    assert all(entity.available for entity in sensor_entities)
    ordinary = next(
        entity
        for entity in sensor_entities
        if entity.entity_description.key == "battery"
    )
    diagnostic = next(
        entity
        for entity in sensor_entities
        if entity.entity_description.key == "protocol_errors"
    )
    assert getattr(ordinary, "extra_state_attributes", None) is None
    assert getattr(diagnostic, "extra_state_attributes", None) is None
    for key in {
        "reconnects",
        "protocol_errors",
        "parser_discards",
        "watchdog_resets",
    }:
        assert (
            next(
                entity
                for entity in sensor_entities
                if entity.entity_description.key == key
            ).entity_description.state_class
            is None
        )

    binary_entities: list[Any] = []
    await cast(Any, binary_sensor.async_setup_entry)(
        None, entry, lambda entities: binary_entities.extend(entities)
    )
    assert len(binary_entities) == len(binary_sensor.BINARY_SENSOR_DESCRIPTIONS)
    binary_values = {
        entity.entity_description.key: entity.is_on for entity in binary_entities
    }
    assert binary_values == {
        "connected": True,
        "telemetry_available": True,
        "settings_available": True,
        "charging": True,
        "discharging": True,
        "ac_output": False,
        "dc_output": True,
        "light_output": True,
    }
    assert all(entity.available for entity in binary_entities)

    device_info = ordinary.device_info
    assert device_info["identifiers"] == {("allpowers_ble", ADDRESS)}
    assert device_info["connections"] == {("bluetooth", ADDRESS)}
    assert device_info["model"] == "R600"
    assert device_info["hw_version"] == "0.3"
    assert device_info["sw_version"] == "3.4"
    assert coordinator.data.status is not None


@pytest.mark.asyncio
async def test_control_entities_expose_advisory_readiness_attribute() -> None:
    entry, _, _, _ = configured_entry()
    control_entities: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda entities: control_entities.extend(entities)
    )
    by_key = {entity.entity_description.key: entity for entity in control_entities}
    assert by_key["ac_output"].extra_state_attributes == {"command_readiness": "ready"}
    assert by_key["light"].extra_state_attributes == {"command_readiness": "ready"}
    assert by_key["eco_mode"].extra_state_attributes == {"command_readiness": "ready"}


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (snapshot(settings_age=100_000), (None, None)),
        (snapshot(settings_data=settings(hardware_version="1.3")), (None, "3.4")),
        (
            snapshot(
                settings_data=settings(firmware_version="0.0", raw_firmware_version=0)
            ),
            ("0.3", None),
        ),
    ],
    ids=("stale", "inconsistent-hardware", "unknown-firmware"),
)
def test_device_info_omits_unusable_observed_versions(
    state: AllpowersSnapshot, expected: tuple[str | None, str | None]
) -> None:
    entry, _, _, _ = configured_entry(state=state)
    info = AllpowersEntity(cast(AllpowersConfigEntry, entry), "battery").device_info
    assert (info.get("hw_version"), info.get("sw_version")) == expected


class _LegacyDeviceInfo(TypedDict, total=False):
    """Home Assistant <=2026.10 DeviceInfo: a TypedDict, i.e. a plain dict."""

    identifiers: set[tuple[str, str]]
    connections: set[tuple[str, str]]
    manufacturer: str
    model: str
    name: str
    hw_version: str
    sw_version: str


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (snapshot(), {"hw_version": "0.3", "sw_version": "3.4"}),
        (snapshot(settings_age=100_000), {}),
        (
            snapshot(settings_data=settings(hardware_version="1.3")),
            {"sw_version": "3.4"},
        ),
        (
            snapshot(
                settings_data=settings(firmware_version="0.0", raw_firmware_version=0)
            ),
            {"hw_version": "0.3"},
        ),
    ],
    ids=("fresh", "stale", "inconsistent-hardware", "unknown-firmware"),
)
def test_device_info_builds_mapping_style_device_info(
    monkeypatch: pytest.MonkeyPatch,
    state: AllpowersSnapshot,
    expected: dict[str, str],
) -> None:
    """Guard the HA boundary contract: DeviceInfo may be a plain dict (#625).

    Fails if device_info mutates DeviceInfo by attribute, or passes an unusable
    version as None instead of omitting it.
    """
    monkeypatch.setattr(entity_module, "DeviceInfo", _LegacyDeviceInfo)
    entry, _, _, _ = configured_entry(state=state)
    info = cast(
        Any,
        AllpowersEntity(cast(AllpowersConfigEntry, entry), "battery").device_info,
    )
    assert type(info) is dict
    assert {k: info[k] for k in ("hw_version", "sw_version") if k in info} == expected
    assert info["model"] == "R600"
    assert info["identifiers"] == {("allpowers_ble", ADDRESS)}


@pytest.mark.asyncio
async def test_entities_become_unavailable_when_data_is_stale() -> None:
    state = snapshot(
        status_age=ConnectionOptions().stale_timeout + 1,
        settings_age=ConnectionOptions().settings_stale_timeout + 1,
    )
    entry, _, _, _ = configured_entry(state=state)

    sensor_entities: list[Any] = []
    await cast(Any, sensor.async_setup_entry)(
        None, entry, lambda entities: sensor_entities.extend(entities)
    )
    availability = {
        entity.entity_description.key: entity.available for entity in sensor_entities
    }
    assert not availability["battery"]
    assert not availability["hardware_version"]
    assert availability["rssi"]
    assert availability["reconnects"]

    binary_entities: list[Any] = []
    await cast(Any, binary_sensor.async_setup_entry)(
        None, entry, lambda entities: binary_entities.extend(entities)
    )
    states = {entity.entity_description.key: entity.is_on for entity in binary_entities}
    assert states["connected"] is True
    assert states["telemetry_available"] is False
    assert states["settings_available"] is False
    charging = next(
        entity
        for entity in binary_entities
        if entity.entity_description.key == "charging"
    )
    assert not charging.available


@pytest.mark.asyncio
async def test_binary_input_output_active_semantics_edge_cases() -> None:
    cases = [
        (0, 0, False, False),
        (1, 0, True, False),
        (0, 1, False, True),
        (250, 120, True, True),
    ]

    for (
        input_power,
        output_power,
        expected_input_active,
        expected_output_active,
    ) in cases:
        entry, _, _, _ = configured_entry(
            state=snapshot(
                status_data=status(
                    input_power_w=input_power,
                    output_power_w=output_power,
                )
            )
        )
        binary_entities: list[Any] = []

        def add_entities(
            entities: list[Any],
            bucket: list[Any] = binary_entities,
        ) -> None:
            bucket.extend(entities)

        await cast(Any, binary_sensor.async_setup_entry)(None, entry, add_entities)
        by_key = {entity.entity_description.key: entity for entity in binary_entities}
        assert by_key["charging"].is_on is expected_input_active
        assert by_key["discharging"].is_on is expected_output_active
        assert by_key["charging"].available
        assert by_key["discharging"].available

    entry, _, _, _ = configured_entry(
        state=replace(snapshot(), status=None, status_monotonic=None)
    )
    binary_entities = []
    await cast(Any, binary_sensor.async_setup_entry)(
        None, entry, lambda entities: binary_entities.extend(entities)
    )
    by_key = {entity.entity_description.key: entity for entity in binary_entities}
    assert by_key["charging"].is_on is None
    assert by_key["discharging"].is_on is None
    assert not by_key["charging"].available
    assert not by_key["discharging"].available


@pytest.mark.asyncio
async def test_switches_send_commands_and_wrap_safety_errors() -> None:
    entry, client, _, _ = configured_entry()
    entities: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda values: entities.extend(values)
    )
    by_key = {entity.entity_description.key: entity for entity in entities}
    assert set(by_key) == {"ac_output", "dc_output", "light", "eco_mode", "car_charger"}
    assert by_key["dc_output"].is_on is True
    assert by_key["ac_output"].is_on is False
    assert by_key["eco_mode"].is_on is True
    assert not by_key["car_charger"].available

    await by_key["ac_output"].async_turn_on(source="test")
    await by_key["dc_output"].async_turn_off()
    await by_key["light"].async_turn_off()
    await by_key["eco_mode"].async_turn_off()
    assert ("set_ac", True) in client.calls
    assert ("set_dc", False) in client.calls
    assert ("set_light", False) in client.calls
    assert ("set_eco", False) in client.calls

    enabled = ConnectionOptions(enable_car_charger=True)
    await entry.runtime_data.coordinator.async_apply_options(enabled)
    assert by_key["car_charger"].available
    await by_key["car_charger"].async_turn_on()
    assert ("set_car_charger", True) in client.calls

    client.errors["set_ac"] = StateUnavailableError(
        "fresh state required", reason="stale_telemetry"
    )
    with pytest.raises(HomeAssistantError) as error_info:
        await by_key["ac_output"].async_turn_on()
    assert_command_error(
        error_info,
        key="command_stale_state",
        cause=StateUnavailableError,
    )

    client.errors["set_ac"] = StateUnavailableError(
        "Output writes are blocked by semantic validation: no semantic contract "
        "is defined for active model profile r600-unverified-revision",
        reason="semantic_validation",
    )
    with pytest.raises(HomeAssistantError) as error_info:
        await by_key["ac_output"].async_turn_on()
    assert_command_error(
        error_info,
        key="command_unsupported",
        cause=StateUnavailableError,
    )

    client.errors["set_eco"] = NotConnectedError("offline")
    with pytest.raises(HomeAssistantError) as error_info:
        await by_key["eco_mode"].async_turn_on()
    assert_command_error(
        error_info,
        key="command_disconnected",
        cause=NotConnectedError,
    )

    client.errors["set_dc"] = StateUnavailableError(
        "Output command confirmation timed out; wait for a fresh status update",
        reason="confirmation_timed_out",
    )
    with pytest.raises(HomeAssistantError) as error_info:
        await by_key["dc_output"].async_turn_on()
    assert_command_error(
        error_info,
        key="command_unconfirmed",
        cause=StateUnavailableError,
    )

    client.errors["set_light"] = TimeoutError("write timeout")
    with pytest.raises(HomeAssistantError) as error_info:
        await by_key["light"].async_turn_on()
    assert_command_error(error_info, key="command_timeout", cause=TimeoutError)

    client.errors["set_car_charger"] = RuntimeError("transport exploded")
    with pytest.raises(HomeAssistantError) as error_info:
        await by_key["car_charger"].async_turn_off()
    assert_command_error(error_info, key="command_transport", cause=RuntimeError)


@pytest.mark.asyncio
async def test_r1500_opt_in_creates_only_selected_output_without_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = "ap-r1500-lite/hw-0.1/fw-0.6/v1"
    entry, client, coordinator, _ = configured_entry()
    exact_settings = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    client.set_snapshot(
        replace(
            snapshot(settings_data=exact_settings),
            model_identity="AP R1500 LITE",
            advertised_name="AP R1500 LITE",
            session_hardware_version="0.1",
            session_raw_hardware_version=0x01,
        )
    )
    listeners: list[Callable[[], None]] = []

    def add_listener(callback: Callable[[], None]) -> Callable[[], None]:
        listeners.append(callback)
        return lambda: None

    monkeypatch.setattr(coordinator, "async_add_listener", add_listener, raising=False)
    entities: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda values: entities.extend(values)
    )
    assert entities == []
    await coordinator.async_apply_options(
        ConnectionOptions(experimental_ac_output_scope=scope)
    )
    for callback in listeners:
        callback()
    assert [entity.entity_description.key for entity in entities] == ["ac_output"]
    assert entities[0].available

    await coordinator.async_apply_options(ConnectionOptions())
    for callback in listeners:
        callback()
    assert not entities[0].available


@pytest.mark.asyncio
async def test_runtime_profile_downgrade_disables_all_switch_controls() -> None:
    entry, client, _, _ = configured_entry()
    entities: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda values: entities.extend(values)
    )
    by_key = {entity.entity_description.key: entity for entity in entities}

    assert by_key["ac_output"].available
    assert by_key["dc_output"].available
    assert by_key["light"].available
    assert by_key["eco_mode"].available
    assert not by_key["car_charger"].available

    enabled = ConnectionOptions(enable_car_charger=True)
    await entry.runtime_data.coordinator.async_apply_options(enabled)
    assert by_key["car_charger"].available

    downgraded = replace(
        client.snapshot(),
        settings=settings(hardware_version="1.0", raw_hardware_version=0x10),
        status=status(),
        status_monotonic=monotonic(),
        settings_monotonic=monotonic(),
    )
    client.set_snapshot(downgraded)

    assert not by_key["ac_output"].available
    assert not by_key["dc_output"].available
    assert not by_key["light"].available
    assert not by_key["eco_mode"].available
    assert not by_key["car_charger"].available


@pytest.mark.asyncio
async def test_mixed_feature_entities_register_and_recover_without_id_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import custom_components.allpowers_ble.entity as entity_module

    entry, _, coordinator, _ = configured_entry()
    original = entity_module.model_feature_capability
    allowed = {
        entity_module.ModelFeature.AC_OUTPUT,
        entity_module.ModelFeature.ECO_MODE,
        entity_module.ModelFeature.WORK_MODE,
    }

    def mixed(support: Any, feature: Any) -> Any:
        return replace(
            original(support, feature),
            production_authorized=feature in allowed,
            physical_presence=entity_module.PhysicalPresence.PRESENT,
        )

    monkeypatch.setattr(entity_module, "model_feature_capability", mixed)
    listeners: list[Callable[[], None]] = []

    def add_listener(callback: Callable[[], None]) -> Callable[[], None]:
        listeners.append(callback)
        return lambda: None

    monkeypatch.setattr(coordinator, "async_add_listener", add_listener, raising=False)
    switches: list[Any] = []
    selects: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda values: switches.extend(values)
    )
    await cast(Any, select.async_setup_entry)(
        None, entry, lambda values: selects.extend(values)
    )
    switch_by_key = {item.entity_description.key: item for item in switches}
    assert set(switch_by_key) == {"ac_output", "eco_mode"}
    assert len(selects) == 1
    assert selects[0]._attr_unique_id.endswith("_work_mode")
    ac_id = switch_by_key["ac_output"]._attr_unique_id

    allowed.remove(entity_module.ModelFeature.AC_OUTPUT)
    allowed.remove(entity_module.ModelFeature.ECO_MODE)
    allowed.remove(entity_module.ModelFeature.WORK_MODE)
    for callback in listeners:
        callback()
    assert not switch_by_key["ac_output"].available
    assert not switch_by_key["eco_mode"].available
    assert not selects[0].available

    allowed.update(
        {
            entity_module.ModelFeature.AC_OUTPUT,
            entity_module.ModelFeature.ECO_MODE,
            entity_module.ModelFeature.WORK_MODE,
        }
    )
    for callback in listeners:
        callback()
    assert len(switches) == 2
    assert switch_by_key["ac_output"].available
    assert switch_by_key["ac_output"]._attr_unique_id == ac_id
    assert selects[0].available


@pytest.mark.asyncio
async def test_selects_handle_known_unknown_and_invalid_values() -> None:
    entry, client, _, _ = configured_entry()
    entities: list[Any] = []
    await cast(Any, select.async_setup_entry)(
        None, entry, lambda values: entities.extend(values)
    )
    work_mode, eco_timeout = entities
    assert work_mode.current_option == "standard"
    assert eco_timeout.current_option == "four_hours"

    await work_mode.async_select_option("fast")
    await eco_timeout.async_select_option("six_hours")
    assert ("set_work_mode", WorkMode.FAST) in client.calls
    assert ("set_eco_timeout", 6) in client.calls

    with pytest.raises(HomeAssistantError) as error_info:
        await work_mode.async_select_option("turbo")
    assert_command_error(error_info, key="command_unsupported", cause=KeyError)

    with pytest.raises(HomeAssistantError) as error_info:
        await eco_timeout.async_select_option("forever")
    assert_command_error(error_info, key="command_unsupported", cause=KeyError)

    client.errors["set_work_mode"] = NotConnectedError("offline")
    with pytest.raises(HomeAssistantError) as error_info:
        await work_mode.async_select_option("mute")
    assert_command_error(
        error_info,
        key="command_disconnected",
        cause=NotConnectedError,
    )

    client.errors["set_eco_timeout"] = StateUnavailableError(
        "Settings writes are blocked by semantic validation: unsupported ECO timeout",
        reason="semantic_validation",
    )
    with pytest.raises(HomeAssistantError) as error_info:
        await eco_timeout.async_select_option("one_hour")
    assert_command_error(
        error_info,
        key="command_unsupported",
        cause=StateUnavailableError,
    )

    unknown = replace(
        client.snapshot(),
        settings=settings(work_mode=None, eco_timeout_hours=3),
    )
    client.set_snapshot(unknown)
    assert work_mode.current_option is None
    assert eco_timeout.current_option is None

    no_settings = replace(client.snapshot(), settings=None, settings_monotonic=None)
    client.set_snapshot(no_settings)
    assert work_mode.current_option is None
    assert eco_timeout.current_option is None


@pytest.mark.asyncio
async def test_experimental_profiles_expose_no_writable_entities() -> None:
    experimental_state = replace(
        snapshot(),
        advertised_name="AP S300",
        model_identity="AP S300",
    )
    entry, _, _, _ = configured_entry(state=experimental_state)

    switch_entities: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda values: switch_entities.extend(values)
    )
    assert switch_entities == []

    select_entities: list[Any] = []
    await cast(Any, select.async_setup_entry)(
        None, entry, lambda values: select_entities.extend(values)
    )
    assert select_entities == []

    button_entities: list[Any] = []
    await cast(Any, button.async_setup_entry)(
        None, entry, lambda values: button_entities.extend(values)
    )
    assert len(button_entities) == 2
    assert {entity._attr_translation_key for entity in button_entities} == {
        "refresh",
        "reconnect",
    }


@pytest.mark.asyncio
async def test_buttons_send_commands_and_wrap_errors() -> None:
    entry, client, _, _ = configured_entry()
    entities: list[Any] = []
    await cast(Any, button.async_setup_entry)(
        None, entry, lambda values: entities.extend(values)
    )
    refresh, reconnect, keepalive = entities
    assert refresh.available

    await refresh.async_press()
    await reconnect.async_press()
    await keepalive.async_press()
    assert ("request_status", None) in client.calls
    assert ("reconnect", "Reconnect requested by user") in client.calls
    assert ("settings_keepalive", None) in client.calls

    client.errors["request_status"] = NotConnectedError("offline")
    with pytest.raises(HomeAssistantError) as error_info:
        await refresh.async_press()
    assert_command_error(
        error_info,
        key="command_disconnected",
        cause=NotConnectedError,
    )

    client.errors["settings_keepalive"] = StateUnavailableError(
        "settings stale", reason="stale_telemetry"
    )
    with pytest.raises(HomeAssistantError) as error_info:
        await keepalive.async_press()
    assert_command_error(
        error_info,
        key="command_stale_state",
        cause=StateUnavailableError,
    )

    client.errors["reconnect"] = RuntimeError("adapter failure")
    with pytest.raises(HomeAssistantError) as error_info:
        await reconnect.async_press()
    assert_command_error(error_info, key="command_transport", cause=RuntimeError)

    client.set_snapshot(disconnected_snapshot())
    assert not refresh.available


@pytest.mark.asyncio
async def test_control_platform_setup_listeners_are_registered_and_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dynamic control setup listeners should register and avoid duplicate entities."""
    entry, _, coordinator, _ = configured_entry()

    listeners: list[Callable[[], None]] = []
    unregistered: list[bool] = []

    def _async_add_listener(callback_fn: Callable[[], None]) -> Callable[[], None]:
        listeners.append(callback_fn)
        return lambda: unregistered.append(True)

    monkeypatch.setattr(
        coordinator, "async_add_listener", _async_add_listener, raising=False
    )

    switch_entities: list[Any] = []
    await cast(Any, switch.async_setup_entry)(
        None, entry, lambda values: switch_entities.extend(values)
    )
    select_entities: list[Any] = []
    await cast(Any, select.async_setup_entry)(
        None, entry, lambda values: select_entities.extend(values)
    )
    button_entities: list[Any] = []
    await cast(Any, button.async_setup_entry)(
        None, entry, lambda values: button_entities.extend(values)
    )

    assert len(listeners) == 3
    assert len(switch_entities) == 5
    assert len(select_entities) == 2
    assert len(button_entities) == 3

    for callback_fn in listeners:
        callback_fn()

    assert len(switch_entities) == 5
    assert len(select_entities) == 2
    assert len(button_entities) == 3

    for unregister in entry._unload_callbacks:
        unregister()
    assert len(unregistered) == 3


@pytest.mark.asyncio
async def test_option_numbers_validate_and_persist_complete_options() -> None:
    entry, _, _, hass = configured_entry()
    entities: list[Any] = []
    await cast(Any, number.async_setup_entry)(
        None, entry, lambda values: entities.extend(values)
    )
    status_interval, keepalive_interval = entities
    assert status_interval.native_value == 20
    assert keepalive_interval.native_value == 9

    await status_interval.async_set_native_value(15)
    assert hass.config_entries.updates[-1][1]["status_interval"] == 15
    await keepalive_interval.async_set_native_value(8)
    assert hass.config_entries.updates[-1][1]["settings_keepalive_interval"] == 480

    with pytest.raises(HomeAssistantError, match="stale_timeout"):
        await status_interval.async_set_native_value(120)


def test_command_exception_translations_are_present() -> None:
    expected = {
        "command_disconnected",
        "command_timeout",
        "command_stale_state",
        "command_unsupported",
        "command_transport",
        "command_unconfirmed",
    }
    root = Path(__file__).resolve().parents[2]
    for relative in (
        "custom_components/allpowers_ble/translations/en.json",
        "custom_components/allpowers_ble/translations/es.json",
    ):
        payload = json.loads((root / relative).read_text(encoding="utf-8"))
        exceptions = payload.get("exceptions", {})
        assert expected.issubset(exceptions)
        assert all(exceptions[key].get("message") for key in expected)
