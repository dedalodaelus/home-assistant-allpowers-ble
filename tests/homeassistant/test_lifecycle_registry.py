"""Real Home Assistant lifecycle tests for registry."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_CHANGE,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
    DOMAIN,
    SERVICE_UUID,
)


from tests.homeassistant.lifecycle_support import (
    reconfigure_address as _reconfigure_address,  # noqa: F401
    bluetooth_callbacks as _bluetooth_callbacks,  # noqa: F401
    StatefulFakeClient,
    _make_entry,
    _setup_cross_entry_device,
    reset_stateful_client,  # noqa: F401
    strict_reload_listener_contract,  # noqa: F401
)


pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
@pytest.mark.parametrize("device_change", ["same_device", "replacement"])
async def test_address_transitions_preserve_or_replace_complete_registries(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    device_change: str,
) -> None:
    """Inspect all records and user customizations through A -> B -> A."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module
    from homeassistant.helpers import area_registry as ar

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address_a = "AA:BB:CC:DD:EE:FF"
    address_b = "11:22:33:44:55:66"
    entry = _make_entry(address_a, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    customized_id = "switch.my_cabin_power"
    entity_id = entities.async_get_entity_id("switch", DOMAIN, f"{address_a}_ac_output")
    entities.async_update_entity(
        entity_id, new_entity_id=customized_id, name="My outlet", icon="mdi:power"
    )
    light_id = entities.async_get_entity_id("switch", DOMAIN, f"{address_a}_light")
    entities.async_update_entity(light_id, disabled_by=er.RegistryEntryDisabler.USER)
    area = ar.async_get(hass).async_create("Cabin")
    original_device = dr.async_entries_for_config_entry(devices, entry.entry_id)[0]
    devices.async_update_device(
        original_device.id, name_by_user="My battery", area_id=area.id
    )
    original_entities = {
        record.entity_id: record
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }
    original_keys = {
        (record.domain, record.unique_id.removeprefix(f"{address_a}_"))
        for record in original_entities.values()
    }
    other_entry = _make_entry("33:44:55:66:77:88", title="Other station")
    other_entry.add_to_hass(hass)
    other_device = devices.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={(DOMAIN, "unrelated")},
        connections={("bluetooth", other_entry.data[CONF_ADDRESS])},
    )
    other_entity = entities.async_get_or_create(
        "sensor",
        DOMAIN,
        "unrelated_battery",
        config_entry=other_entry,
        device_id=other_device.id,
    )

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    previous_entities = set(original_entities)
    previous_device_id = original_device.id
    registry_ids = []
    for address in (address_b, address_a):
        monkeypatch.setattr(
            flow_module.bluetooth,
            "async_discovered_service_info",
            lambda hass, connectable, address=address: [
                SimpleNamespace(
                    address=address, name="ALLPOWERS R600", service_uuids=[SERVICE_UUID]
                )
            ],
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_ADDRESS: address,
                CONF_DEVICE_NAME: "ALLPOWERS R600",
                CONF_DEVICE_CHANGE: device_change,
            },
        )
        assert result["type"] == "abort"
        await hass.async_block_till_done()
        registry_id = entry.data[CONF_REGISTRY_ID]
        registry_ids.append(registry_id)
        current_entities = {
            record.entity_id: record
            for record in er.async_entries_for_config_entry(entities, entry.entry_id)
        }
        current_devices = dr.async_entries_for_config_entry(devices, entry.entry_id)
        assert len(current_entities) == len(original_entities)
        assert len(current_devices) == 1
        device = current_devices[0]
        assert device.identifiers == {(DOMAIN, registry_id)}
        assert device.connections == {("bluetooth", address)}
        assert {
            (record.domain, record.unique_id.removeprefix(f"{registry_id}_"))
            for record in current_entities.values()
        } == original_keys
        assert all(
            record.unique_id.startswith(f"{registry_id}_")
            and record.device_id == device.id
            for record in current_entities.values()
        )
        if device_change == "same_device":
            assert set(current_entities) == set(original_entities)
            assert device.id == original_device.id
            assert device.name_by_user == "My battery"
            assert device.area_id == area.id
            assert current_entities[customized_id].name == "My outlet"
            assert current_entities[customized_id].icon == "mdi:power"
            for entity_id, original in original_entities.items():
                current = current_entities[entity_id]
                assert (
                    current.name,
                    current.icon,
                    current.disabled_by,
                    current.hidden_by,
                    current.area_id,
                    current.labels,
                    current.options,
                ) == (
                    original.name,
                    original.icon,
                    original.disabled_by,
                    original.hidden_by,
                    original.area_id,
                    original.labels,
                    original.options,
                )
        else:
            assert set(current_entities).isdisjoint(previous_entities)
            assert set(current_entities).isdisjoint(original_entities)
            assert entities.async_get(customized_id) is None
            assert device.id != previous_device_id
            assert device.name_by_user is None
            assert device.area_id is None
        assert entities.async_get(other_entity.entity_id) == other_entity
        assert devices.async_get(other_device.id) == other_device
        assert len(entities.entities) == len(current_entities) + 1
        assert len(devices.devices) == 2
        previous_entities = set(current_entities)
        previous_device_id = device.id
        assert len(bluetooth_callbacks) == 1
    assert (registry_ids[0] == registry_ids[1]) == (device_change == "same_device")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []


@pytest.mark.asyncio
async def test_replacement_preserves_other_entry_device_after_reload(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address,
) -> None:
    """Replacement and reload must preserve the other entry's device record."""
    del enable_custom_integrations
    scenario = await _setup_cross_entry_device(hass, monkeypatch)
    entry = scenario["entry"]
    address_a = scenario["address_a"]
    address_b = scenario["address_b"]
    entities = scenario["entities"]
    devices = scenario["devices"]
    original_device = scenario["original_device"]
    other_device_id = scenario["other_device_id"]
    other_entry = scenario["other_entry"]
    other_entity = scenario["other_entity"]
    area = scenario["area"]
    original_entity_ids = scenario["original_entity_ids"]
    original_identifiers = scenario["original_identifiers"]
    original_connections = scenario["original_connections"]

    assert original_device.id != other_device_id
    assert original_connections == {(dr.CONNECTION_BLUETOOTH, address_a)}

    result = await reconfigure_address(entry, address_b, "replacement")
    assert result["type"] == "abort"
    await hass.async_block_till_done()

    preserved_device = devices.async_get(other_device_id)
    assert preserved_device is not None
    assert preserved_device.config_entry_id == other_entry.entry_id
    assert preserved_device.identifiers == original_identifiers
    assert preserved_device.connections == original_connections
    assert preserved_device.name_by_user == "Shared battery"
    assert preserved_device.area_id == area.id
    assert entities.async_get(other_entity.entity_id) == other_entity
    assert other_entity.device_id == preserved_device.id

    replacement_devices = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert len(replacement_devices) == 1
    replacement_device = replacement_devices[0]
    assert replacement_device.id != preserved_device.id
    assert replacement_device.connections == {(dr.CONNECTION_BLUETOOTH, address_b)}
    current_entity_ids = {
        record.entity_id
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }
    assert current_entity_ids.isdisjoint(original_entity_ids)
    assert all(
        record.device_id == replacement_device.id
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    )

    replacement_device_id = replacement_device.id
    replacement_entities = {
        record.entity_id: (record.unique_id, record.device_id)
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_PREVIOUS_REGISTRY_ID not in entry.data
    assert CONF_REPLACE_DEVICE not in entry.data
    assert StatefulFakeClient.instances[-1].address == address_b

    reloaded_device = devices.async_get(replacement_device_id)
    assert reloaded_device is not None
    assert reloaded_device.connections == {(dr.CONNECTION_BLUETOOTH, address_b)}
    assert {
        record.entity_id: (record.unique_id, record.device_id)
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    } == replacement_entities

    preserved_device = devices.async_get(other_device_id)
    assert preserved_device is not None
    assert preserved_device.config_entry_id == other_entry.entry_id
    assert preserved_device.identifiers == original_identifiers
    assert preserved_device.connections == original_connections
    assert preserved_device.name_by_user == "Shared battery"
    assert preserved_device.area_id == area.id
    assert entities.async_get(other_entity.entity_id) == other_entity
    assert other_entity.device_id == preserved_device.id
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_same_device_migration_ignores_other_entry_destination_connection(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address,
) -> None:
    """Migration to another entry's connection preserves both owned devices."""
    del enable_custom_integrations
    scenario = await _setup_cross_entry_device(
        hass, monkeypatch, other_address="11:22:33:44:55:66"
    )
    entry = scenario["entry"]
    other_entry = scenario["other_entry"]
    entities = scenario["entities"]
    devices = scenario["devices"]
    original_device = scenario["original_device"]
    other_device_id = scenario["other_device_id"]
    other_entity = scenario["other_entity"]
    area = scenario["area"]
    address_b = scenario["address_b"]
    original_ids = set(original_device.identifiers)
    original_identifier = next(
        identifier for identifier in original_ids if identifier[0] == DOMAIN
    )
    own_entity_records = er.async_entries_for_config_entry(entities, entry.entry_id)
    assert own_entity_records
    own_entity = next(
        record for record in own_entity_records if record.domain == "switch"
    )
    custom_entity_id = "switch.my_cabin_power"
    entities.async_update_entity(
        own_entity.entity_id,
        new_entity_id=custom_entity_id,
        name="Cabin outlet",
        icon="mdi:power-plug",
    )
    devices.async_update_device(
        original_device.id, name_by_user="My power station", area_id=area.id
    )
    entities.async_update_entity(
        other_entity.entity_id,
        new_entity_id="sensor.other_station_battery",
        name="Other battery",
        icon="mdi:battery",
    )
    other_entity = entities.async_get("sensor.other_station_battery")
    own_entity = entities.async_get(custom_entity_id)
    original_device = devices.async_get(original_device.id)
    assert other_entity is not None
    assert own_entity is not None
    assert original_device is not None
    other_device = devices.async_get(other_device_id)
    assert other_device is not None
    other_device_state = (
        other_device.config_entry_id,
        set(other_device.identifiers),
        set(other_device.connections),
        other_device.name_by_user,
        other_device.area_id,
    )

    result = await reconfigure_address(entry, address_b, "same_device")
    assert result["type"] == "abort"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_ADDRESS] == address_b
    assert entry.runtime_data.client.address == address_b
    assert len(StatefulFakeClient.instances) == 2
    migrated_device = devices.async_get(original_device.id)
    assert migrated_device is not None
    assert migrated_device.config_entry_id == entry.entry_id
    registry_id = entry.data[CONF_REGISTRY_ID]
    assert migrated_device.identifiers == (original_ids - {original_identifier}) | {
        (DOMAIN, registry_id)
    }
    assert migrated_device.connections == {(dr.CONNECTION_BLUETOOTH, address_b)}
    assert migrated_device.name_by_user == "My power station"
    assert migrated_device.area_id == area.id
    migrated_entity = entities.async_get(custom_entity_id)
    assert migrated_entity is not None
    assert migrated_entity.device_id == migrated_device.id
    assert migrated_entity.name == "Cabin outlet"
    assert migrated_entity.icon == "mdi:power-plug"
    assert migrated_entity.unique_id.startswith(f"{registry_id}_")

    other_device = devices.async_get(other_device_id)
    assert other_device is not None
    assert (
        other_device.config_entry_id,
        set(other_device.identifiers),
        set(other_device.connections),
        other_device.name_by_user,
        other_device.area_id,
    ) == other_device_state
    assert other_device.connections == {(dr.CONNECTION_BLUETOOTH, address_b)}
    assert entities.async_get(other_entity.entity_id) == other_entity
    assert other_entity.device_id == other_device.id

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.client.address == address_b
    assert devices.async_get(original_device.id) == migrated_device
    assert entities.async_get(custom_entity_id) == migrated_entity
    assert devices.async_get(other_device_id) == other_device
    assert entities.async_get(other_entity.entity_id) == other_entity
    assert other_device.config_entry_id == other_entry.entry_id
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_registry_id", [None, "stable-source"])
async def test_failed_replacement_can_roll_back_to_original_device(
    hass,
    enable_custom_integrations,
    monkeypatch,
    reconfigure_address,
    source_registry_id,
) -> None:
    """An uncompleted replacement must not destroy the restored source identity."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from custom_components.allpowers_ble.const import CONF_PREVIOUS_REGISTRY_ID

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address_a = "AA:BB:CC:DD:EE:FF"
    address_b = "11:22:33:44:55:66"
    entry = _make_entry(address_a, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    if source_registry_id:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REGISTRY_ID: source_registry_id}
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    entity_id = entities.async_get_entity_id(
        "switch", DOMAIN, f"{source_registry_id or address_a}_ac_output"
    )
    entities.async_update_entity(
        entity_id, new_entity_id="switch.my_power", name="My outlet", icon="mdi:power"
    )
    device = dr.async_entries_for_config_entry(devices, entry.entry_id)[0]
    devices.async_update_device(device.id, name_by_user="Original battery")
    original_entities = {
        record.entity_id: record
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }
    original_device = devices.async_get(device.id)

    async def wait_ready(client, timeout):
        del timeout
        if client.address == address_b:
            raise TimeoutError("Replacement never delivered telemetry")

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    result = await reconfigure_address(entry, address_b, "replacement")
    assert result["type"] == "abort"
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert {
        record.entity_id: record
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    } == original_entities
    assert devices.async_get(device.id) == original_device
    result = await reconfigure_address(entry, address_a, "same_device")
    assert result["type"] == "abort"
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_PREVIOUS_REGISTRY_ID not in entry.data
    assert {
        record.entity_id: record
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    } == original_entities
    restored = devices.async_get(device.id)
    assert restored.id == original_device.id
    assert restored.identifiers == original_device.identifiers
    assert restored.connections == original_device.connections
    assert restored.name_by_user == original_device.name_by_user
    assert restored.area_id == original_device.area_id
    assert len(devices.devices) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery_choice", ["same_device", "replacement"])
@pytest.mark.parametrize("fail_after", [1, 3])
async def test_partial_migration_recovers_at_the_same_address(
    hass,
    enable_custom_integrations,
    monkeypatch,
    reconfigure_address,
    recovery_choice,
    fail_after,
) -> None:
    """A partially migrated registry can retry or explicitly replace at target B."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from custom_components.allpowers_ble.const import CONF_PREVIOUS_REGISTRY_ID

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address_a = "AA:BB:CC:DD:EE:FF"
    address_b = "11:22:33:44:55:66"
    entry = _make_entry(address_a, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    original_ids = {
        record.entity_id
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }
    original_device = dr.async_entries_for_config_entry(devices, entry.entry_id)[0]
    update_entity = entities.async_update_entity
    calls = 0

    def injected_update(entity_id, **kwargs):
        nonlocal calls
        if "new_unique_id" in kwargs:
            calls += 1
            if calls >= fail_after + 1:
                raise HomeAssistantError("Injected migration failure")
        return update_entity(entity_id, **kwargs)

    monkeypatch.setattr(entities, "async_update_entity", injected_update)
    result = await reconfigure_address(entry, address_b, "same_device")
    assert result["type"] == "abort"
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert CONF_PREVIOUS_REGISTRY_ID in entry.data
    assert (
        sum(
            record.unique_id.startswith(f"{entry.data[CONF_REGISTRY_ID]}_")
            for record in er.async_entries_for_config_entry(entities, entry.entry_id)
        )
        == fail_after
    )
    monkeypatch.setattr(entities, "async_update_entity", update_entity)
    result = await reconfigure_address(entry, address_b, recovery_choice)
    assert result["type"] == "abort"
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_PREVIOUS_REGISTRY_ID not in entry.data
    current = er.async_entries_for_config_entry(entities, entry.entry_id)
    assert len(current) == len(original_ids)
    assert all(
        record.unique_id.startswith(f"{entry.data[CONF_REGISTRY_ID]}_")
        for record in current
    )
    current_ids = {record.entity_id for record in current}
    device = dr.async_entries_for_config_entry(devices, entry.entry_id)[0]
    if recovery_choice == "same_device":
        assert current_ids == original_ids
        assert device.id == original_device.id
    else:
        assert current_ids.isdisjoint(original_ids)
        assert device.id != original_device.id
    assert device.connections == {("bluetooth", address_b)}
    assert len(devices.devices) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_pending_registry_conflict_can_be_replaced_at_the_same_address(
    hass, enable_custom_integrations, monkeypatch, reconfigure_address
) -> None:
    """An unexpected owned record discovered during startup has an explicit recovery."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from custom_components.allpowers_ble.const import CONF_PREVIOUS_REGISTRY_ID

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address_a = "AA:BB:CC:DD:EE:FF"
    address_b = "11:22:33:44:55:66"
    entry = _make_entry(address_a, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    original_ids = {
        record.entity_id
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }

    async def wait_ready(client, timeout):
        del timeout
        if client.address == address_b:
            entities.async_get_or_create(
                "sensor", DOMAIN, "unexpected_battery", config_entry=entry
            )

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    assert (await reconfigure_address(entry, address_b, "same_device"))[
        "type"
    ] == "abort"
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert CONF_PREVIOUS_REGISTRY_ID in entry.data
    before = dict(entry.data)
    result = await reconfigure_address(entry, address_b, "same_device")
    assert result["type"] == "form"
    assert result["errors"] == {"base": "registry_conflict"}
    assert entry.data == before
    result = await reconfigure_address(entry, address_b, "replacement")
    assert result["type"] == "abort"
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_PREVIOUS_REGISTRY_ID not in entry.data
    current = er.async_entries_for_config_entry(entities, entry.entry_id)
    assert len(current) == len(original_ids)
    assert {record.entity_id for record in current}.isdisjoint(original_ids)
    assert entities.async_get_entity_id("sensor", DOMAIN, "unexpected_battery") is None
    assert await hass.config_entries.async_unload(entry.entry_id)
