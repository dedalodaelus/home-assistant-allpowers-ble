"""Real Home Assistant lifecycle tests: reconfigure."""

from __future__ import annotations
import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
import pytest
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from custom_components.allpowers_ble.config_flow import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_CHANGE,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
    DOMAIN,
    SERVICE_UUID,
)
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _make_entry,
    _setup_cross_entry_device,
)

pytestmark = pytest.mark.homeassistant


def _assert_reconfigured_entry(entry: Any, address: str, name: str) -> None:
    if entry.state is not ConfigEntryState.LOADED:
        raise AssertionError("reconfigured entry is not loaded")
    if entry.data[CONF_ADDRESS] != address or entry.data[CONF_DEVICE_NAME] != name:
        raise AssertionError("entry did not retain the latest reconfigure data")


@pytest.mark.asyncio
async def test_setup_reconciles_options_changed_during_initialization(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Options saved during startup are applied without replacing the BLE client."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    first_wait_started = asyncio.Event()
    allow_first_wait = asyncio.Event()

    async def wait_ready(client: StatefulFakeClient, timeout: float) -> None:
        del timeout
        if client is StatefulFakeClient.instances[0]:
            first_wait_started.set()
            await allow_first_wait.wait()

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)

    setup_task = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    await first_wait_started.wait()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            SECTION_CONNECTION_HEALTH: {"status_interval": 15, "stale_timeout": 31},
            SECTION_ADVANCED_TIMING: {},
            SECTION_EXPERIMENTAL_CONTROLS: {},
        },
    )
    assert result["type"] == "create_entry"
    allow_first_wait.set()

    assert await setup_task
    await hass.async_block_till_done()
    assert len(StatefulFakeClient.instances) == 1
    active_client = StatefulFakeClient.instances[0]
    assert not active_client.stopped
    assert active_client.options.status_interval == 15
    assert active_client.options.stale_timeout == 31
    assert entry.runtime_data.client is active_client
    assert len(bluetooth_callbacks) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_setup_reconciles_reconfigure_when_obsolete_startup_times_out(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """An obsolete client's timeout must start the new address in the same setup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address = "AA:BB:CC:DD:EE:FF"
    target_address = "11:22:33:44:55:66"
    wait_started = asyncio.Event()
    time_out = asyncio.Event()

    async def wait_ready(client: StatefulFakeClient, timeout: float) -> None:
        del timeout
        if client.address == address:
            wait_started.set()
            await time_out.wait()
            raise TimeoutError("Old address never delivered telemetry")

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            SimpleNamespace(
                address=target_address,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)

    entry = _make_entry(address, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    states = []
    unsubscribe = entry.async_on_state_change(lambda: states.append(entry.state))
    setup_task = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    await wait_started.wait()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_ADDRESS: target_address,
            CONF_DEVICE_NAME: "Latest station",
            CONF_DEVICE_CHANGE: "same_device",
        },
    )
    assert result["type"] == "abort"
    time_out.set()

    assert await setup_task
    await hass.async_block_till_done()
    unsubscribe()
    assert ConfigEntryState.SETUP_RETRY not in states
    assert entry.state is ConfigEntryState.LOADED
    assert [client.address for client in StatefulFakeClient.instances] == [
        address,
        target_address,
    ]
    first_client, active_client = StatefulFakeClient.instances
    assert first_client.stopped
    assert first_client.callback is None
    assert entry.runtime_data.client is active_client
    assert active_client.snapshot().advertised_name == "Latest station"
    assert len(bluetooth_callbacks) == 1
    assert bluetooth_callbacks[0][1]["address"] == target_address
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []


@pytest.mark.asyncio
async def test_no_op_reconfigure_does_not_reload_an_unloaded_entry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Without a listener, unchanged data only triggers recovery for failed setup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    initial_data = dict(entry.data)

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_ADDRESS: entry.data[CONF_ADDRESS], CONF_DEVICE_NAME: "ALLPOWERS R600"},
    )
    assert result["type"] == "abort"
    await hass.async_block_till_done()
    assert entry.data == initial_data
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert len(StatefulFakeClient.instances) == 1
    assert bluetooth_callbacks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_first", [False, True])
async def test_setup_reconciles_config_changed_during_pending_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    replace_first: bool,
) -> None:
    """A second reconfigure during reload setup wins before the new client is ready."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    first_address = "AA:BB:CC:DD:EE:FF"
    pending_address = "11:22:33:44:55:66"
    latest_address = "22:33:44:55:66:77"
    entry = _make_entry(first_address, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    original_device = dr.async_entries_for_config_entry(
        dr.async_get(hass), entry.entry_id
    )[0]
    replacement_started = asyncio.Event()
    allow_replacement = asyncio.Event()

    async def wait_ready(client: StatefulFakeClient, timeout: float) -> None:
        del timeout
        if client.address == pending_address:
            replacement_started.set()
            await allow_replacement.wait()

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    discovered_address = pending_address
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            SimpleNamespace(
                address=discovered_address,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )

    async def reconfigure(address: str, name: str) -> None:
        nonlocal discovered_address
        discovered_address = address
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_ADDRESS: address,
                CONF_DEVICE_NAME: name,
                CONF_DEVICE_CHANGE: (
                    "replacement"
                    if replace_first and address == pending_address
                    else "same_device"
                ),
            },
        )
        assert result["type"] == "abort"

    await reconfigure(pending_address, "Pending station")
    await replacement_started.wait()
    assert entry.state is ConfigEntryState.SETUP_IN_PROGRESS

    await reconfigure(latest_address, "Latest station")
    allow_replacement.set()
    await hass.async_block_till_done()

    _assert_reconfigured_entry(entry, latest_address, "Latest station")
    assert entry.runtime_data.client.address == latest_address
    assert [client.address for client in StatefulFakeClient.instances] == [
        first_address,
        pending_address,
        latest_address,
    ]
    assert StatefulFakeClient.instances[0].stopped
    assert StatefulFakeClient.instances[1].stopped
    active_devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), entry.entry_id
    )
    assert len(active_devices) == 1
    assert (active_devices[0].id == original_device.id) is not replace_first
    assert active_devices[0].connections == {("bluetooth", latest_address)}
    assert len(bluetooth_callbacks) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("device_change", ["same_device", "replacement"])
async def test_address_transitions_preserve_or_replace_complete_registries(
    hass: HomeAssistant,
    enable_custom_integrations: None,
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
    assert entity_id is not None
    entities.async_update_entity(
        entity_id, new_entity_id=customized_id, name="My outlet", icon="mdi:power"
    )
    light_id = entities.async_get_entity_id("switch", DOMAIN, f"{address_a}_light")
    assert light_id is not None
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

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    previous_entities = set(original_entities)
    previous_device_id = original_device.id
    registry_ids: list[str] = []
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
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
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
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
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
