"""Home Assistant control discovery and action contracts."""

from __future__ import annotations

from typing import Any, cast

import pytest

from scripts.hil import api, discovery


def test_discovery_maps_only_unambiguous_integration_control_entities() -> None:
    """Renamed controls resolve by owner/domain/key and ambiguous keys disappear."""
    entities = [
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.renamed_ac",
            "unique_id": "registry_ac_output",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.second_ac",
            "unique_id": "registry_ac_output",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.dc_power",
            "unique_id": "registry_dc_output",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.car_charger",
            "unique_id": "registry_car_charger",
            "config_entry_id": "entry-1",
            "disabled_by": "user",
        },
        {
            "device_id": "device-1",
            "platform": "foreign_integration",
            "entity_id": "select.work_mode",
            "unique_id": "registry_work_mode",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "sensor.work_mode",
            "unique_id": "registry_work_mode",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "other-device",
            "platform": "allpowers_ble",
            "entity_id": "select.work_mode",
            "unique_id": "registry_work_mode",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
    ]
    devices = [
        {
            "id": "device-1",
            "config_entry_id": "entry-1",
            "identifiers": [["allpowers_ble", "private-registry-id"]],
            "model": "R600",
        }
    ]
    entries = [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}]

    (device,) = discovery.find_devices(entities, devices, entries)

    assert device.control_entities == {"dc_output": "switch.dc_power"}
    assert device.config_entry_id == "entry-1"


def test_discovery_maps_only_linked_integration_read_only_refresh_button() -> None:
    entities = [
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "button.r600_actualizar_estado",
            "unique_id": "registry_refresh",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "button.foreign_refresh",
            "unique_id": "registry_refresh",
            "config_entry_id": "entry-2",
            "disabled_by": None,
        },
    ]
    devices = [
        {
            "id": "device-1",
            "config_entry_id": "entry-1",
            "identifiers": [["allpowers_ble", "private-registry-id"]],
            "model": "R600",
        }
    ]
    entries = [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}]

    (device,) = discovery.find_devices(entities, devices, entries)

    assert device.refresh_button is None


@pytest.mark.parametrize(
    "changes",
    [
        {"platform": "foreign_integration"},
        {"device_id": "other-device"},
        {"disabled_by": "user"},
        {"entity_id": "button.invalid.name"},
        {"config_entry_id": "other-entry"},
    ],
)
def test_refresh_discovery_rejects_untrusted_or_invalid_registry_rows(
    changes: dict[str, str],
) -> None:
    entity = {
        "device_id": "device-1",
        "platform": "allpowers_ble",
        "entity_id": "button.r600_actualizar_estado",
        "unique_id": "registry_refresh",
        "config_entry_id": "entry-1",
        "disabled_by": None,
    }
    entity.update(changes)
    (device,) = discovery.find_devices(
        [entity],
        [
            {
                "id": "device-1",
                "config_entry_id": "entry-1",
                "identifiers": [["allpowers_ble", "private-registry-id"]],
                "model": "R600",
            }
        ],
        [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}],
    )
    assert device.refresh_button is None


def test_refresh_discovery_rejects_ambiguous_owned_buttons() -> None:
    first = {
        "device_id": "device-1",
        "platform": "allpowers_ble",
        "entity_id": "button.r600_refresh",
        "unique_id": "registry_refresh",
        "config_entry_id": "entry-1",
        "disabled_by": None,
    }
    second = {**first, "entity_id": "button.r600_actualizar_estado"}
    (device,) = discovery.find_devices(
        [first, second],
        [
            {
                "id": "device-1",
                "config_entry_id": "entry-1",
                "identifiers": [["allpowers_ble", "private-registry-id"]],
                "model": "R600",
            }
        ],
        [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}],
    )
    assert device.refresh_button is None


def test_control_state_filters_unavailable_states_and_unknown_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only current values and select choices defined by the integration survive."""
    client = api.HAClient("http://127.0.0.1:8123", "token")
    payloads = {
        "select.mode": {
            "state": "standard",
            "attributes": {"options": ["mute", "standard", "fast", "unsafe"]},
        },
        "switch.offline": {"state": "unavailable", "attributes": {}},
    }
    monkeypatch.setattr(client, "entity_state", payloads.__getitem__)

    assert client.control_state("work_mode", "select.mode") == {
        "available": True,
        "state": "standard",
        "options": ["fast", "mute", "standard"],
    }
    assert client.control_state("ac_output", "switch.offline") == {
        "available": False,
        "state": None,
        "options": [],
    }
    payloads["switch.online"] = {"state": "on", "attributes": {}}
    assert client.control_state("eco_mode", "switch.online")["options"] == [
        "off",
        "on",
    ]


def test_call_control_only_sends_allowlisted_service_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    commands: list[dict[str, Any]] = []

    def websocket(rows: list[dict[str, Any]]) -> list[Any]:
        commands.extend(rows)
        return [{"context": {}}]

    monkeypatch.setattr(client, "websocket", websocket)
    client.call_control("ac_output", "switch.station_ac", "on")
    client.call_control("work_mode", "select.station_mode", "fast")
    assert commands == [
        {
            "type": "call_service",
            "domain": "switch",
            "service": "turn_on",
            "target": {"entity_id": "switch.station_ac"},
        },
        {
            "type": "call_service",
            "domain": "select",
            "service": "select_option",
            "service_data": {"option": "fast"},
            "target": {"entity_id": "select.station_mode"},
        },
    ]


@pytest.mark.parametrize(
    "entity_id",
    [
        "button.r600_actualizar_estado",
        "button.r600_refresh",
        "button.r600_refresh_status",
        "button.my_custom_refresh_name",
    ],
)
def test_request_read_only_refresh_uses_only_the_discovered_button(
    monkeypatch: pytest.MonkeyPatch,
    entity_id: str,
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    commands: list[dict[str, Any]] = []

    def websocket(rows: list[dict[str, Any]]) -> list[Any]:
        commands.extend(rows)
        return [{"context": {}}]

    monkeypatch.setattr(client, "websocket", websocket)

    button = api.ReadOnlyRefreshButton(
        entity_id=entity_id,
        unique_id="registry_refresh",
        platform="allpowers_ble",
        device_id="device-1",
        config_entry_id="entry-1",
    )
    client.request_read_only_refresh(button)

    assert commands == [
        {
            "type": "call_service",
            "domain": "button",
            "service": "press",
            "target": {"entity_id": entity_id},
        }
    ]
    for untrusted in (
        "button.other_domain_press",
        api.ReadOnlyRefreshButton(
            entity_id="button.foreign_refresh",
            unique_id="registry_refresh",
            platform="foreign_integration",
            device_id="device-1",
            config_entry_id="entry-1",
        ),
        api.ReadOnlyRefreshButton(
            entity_id="button.malformed.id",
            unique_id="registry_refresh",
            platform="allpowers_ble",
            device_id="device-1",
            config_entry_id="entry-1",
        ),
    ):
        with pytest.raises(api.HAAPIError):
            client.request_read_only_refresh(cast(api.ReadOnlyRefreshButton, untrusted))
    assert len(commands) == 1


@pytest.mark.parametrize(
    ("key", "entity_id", "value", "domain", "service", "service_data"),
    [
        (key, f"switch.station_{key}", value, "switch", service, None)
        for key in ("ac_output", "dc_output", "light", "eco_mode", "car_charger")
        for value, service in (("on", "turn_on"), ("off", "turn_off"))
    ]
    + [
        (
            "work_mode",
            "select.station_mode",
            option,
            "select",
            "select_option",
            {"option": option},
        )
        for option in ("mute", "standard", "fast")
    ]
    + [
        (
            "eco_timeout",
            "select.station_timeout",
            option,
            "select",
            "select_option",
            {"option": option},
        )
        for option in ("one_hour", "two_hours", "four_hours", "six_hours")
    ],
)
def test_call_control_maps_supported_controls_to_narrow_services(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    entity_id: str,
    value: str,
    domain: str,
    service: str,
    service_data: dict[str, str] | None,
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    commands: list[dict[str, Any]] = []

    def websocket(rows: list[dict[str, Any]]) -> list[Any]:
        commands.extend(rows)
        return [{"context": {}}]

    monkeypatch.setattr(client, "websocket", websocket)
    client.call_control(key, entity_id, value)

    expected = {
        "type": "call_service",
        "domain": domain,
        "service": service,
        "target": {"entity_id": entity_id},
    }
    if service_data is not None:
        expected["service_data"] = service_data
    assert commands == [expected]


@pytest.mark.parametrize(
    ("key", "entity_id", "value"),
    [
        ("ac_output", "switch.station_ac", "toggle"),
        ("work_mode", "select.station_mode", "unsafe"),
        ("unknown", "switch.station_ac", "on"),
        ("ac_output", "light.station_ac", "on"),
    ],
)
def test_call_control_rejects_unallowlisted_actions(
    key: str,
    entity_id: str,
    value: str,
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    with pytest.raises(api.HAAPIError):
        client.call_control(key, entity_id, value)
