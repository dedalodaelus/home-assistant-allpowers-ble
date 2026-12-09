"""Real Home Assistant lifecycle tests: migration."""

from __future__ import annotations
import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from custom_components.allpowers_ble import diagnostics
from custom_components.allpowers_ble.config_flow import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_NAME,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    DOMAIN,
)
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _make_entry,
)

pytestmark = pytest.mark.homeassistant


def _assert_registry_marker_removed(entry: Any) -> None:
    if CONF_PREVIOUS_REGISTRY_ID in entry.data:
        raise AssertionError("previous registry marker remains after recovery")


def _assert_entry_recovered(entry: Any) -> None:
    if entry.state is not ConfigEntryState.LOADED:
        raise AssertionError("config entry did not recover to loaded")
    _assert_registry_marker_removed(entry)


def _assert_no_reload_scheduled(entry_ids: list[str]) -> None:
    if entry_ids:
        raise AssertionError("failed unload scheduled a futile reload")


def _assert_failed_unload_without_reload(entry: Any, entry_ids: list[str]) -> None:
    if entry.state is not ConfigEntryState.FAILED_UNLOAD:
        raise AssertionError("entry did not reach failed-unload state")
    _assert_no_reload_scheduled(entry_ids)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_registry_id", [None, "stable-source"])
async def test_failed_replacement_can_roll_back_to_original_device(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
    source_registry_id: str | None,
) -> None:
    """An uncompleted replacement must not destroy the restored source identity."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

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
    assert entity_id is not None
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
    assert isinstance(original_device, dr.DeviceEntry)

    async def wait_ready(client: StatefulFakeClient, timeout: float) -> None:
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
    _assert_entry_recovered(entry)
    assert {
        record.entity_id: record
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    } == original_entities
    restored = devices.async_get(device.id)
    assert isinstance(restored, dr.DeviceEntry)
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
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
    recovery_choice: str,
    fail_after: int,
) -> None:
    """A partially migrated registry can retry or explicitly replace at target B."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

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

    def injected_update(entity_id: str, **kwargs: Any) -> Any:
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
    _assert_entry_recovered(entry)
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
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
) -> None:
    """An unexpected owned record discovered during startup has an explicit recovery."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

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

    async def wait_ready(client: StatefulFakeClient, timeout: float) -> None:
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
    _assert_entry_recovered(entry)
    current = er.async_entries_for_config_entry(entities, entry.entry_id)
    assert len(current) == len(original_ids)
    assert {record.entity_id for record in current}.isdisjoint(original_ids)
    assert entities.async_get_entity_id("sensor", DOMAIN, "unexpected_battery") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["false", "platform_exception", "shutdown_exception"]
)
@pytest.mark.parametrize("trigger", ["manual", "update"])
async def test_failed_unload_is_terminal_and_updates_require_restart(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
    failure: str,
    trigger: str,
) -> None:
    """Core FAILED_UNLOAD must not produce futile reloads or hide restart recovery."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from homeassistant.config_entries import OperationNotAllowed
    from homeassistant.helpers import issue_registry as ir

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    client = runtime.client
    original_entities = dict(er.async_get(hass).entities)
    original_devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), entry.entry_id
    )
    state_subscriptions = []
    subscribe = entry.async_on_state_change

    def track_state_subscription(callback: Callable[..., Any]) -> Callable[[], None]:
        state_subscriptions.append(callback)
        unsubscribe = subscribe(callback)

        def remove() -> None:
            unsubscribe()
            state_subscriptions.remove(callback)

        return remove

    monkeypatch.setattr(entry, "async_on_state_change", track_state_subscription)
    shutdown = runtime.coordinator.async_shutdown

    async def fail_platforms(*args: Any) -> bool:
        del args
        if failure == "platform_exception":
            raise HomeAssistantError("Injected platform unload error")
        return False

    async def fail_shutdown() -> None:
        raise HomeAssistantError("Injected coordinator shutdown error")

    if failure == "shutdown_exception":
        monkeypatch.setattr(runtime.coordinator, "async_shutdown", fail_shutdown)
    else:
        monkeypatch.setattr(
            hass.config_entries, "async_unload_platforms", fail_platforms
        )

    scheduled: list[str] = []
    schedule_reload = hass.config_entries.async_schedule_reload

    def track_reload(entry_id: str) -> None:
        scheduled.append(entry_id)
        schedule_reload(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", track_reload)
    if trigger == "manual":
        assert not await hass.config_entries.async_unload(entry.entry_id)
    else:
        hass.config_entries.async_update_entry(entry, title="Pending new title")
        await hass.async_block_till_done()
        assert scheduled == [entry.entry_id]
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    await hass.async_block_till_done()
    assert state_subscriptions == []
    assert not entry.state.recoverable
    monkeypatch.setattr(runtime.coordinator, "async_shutdown", shutdown)
    assert entry.runtime_data is runtime
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"{entry.entry_id}_failed_unload"
    )
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.is_persistent
    assert not issue.is_fixable
    client.set_snapshot(client.snapshot())
    await hass.async_block_till_done()
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_failed_unload")
        is not None
    )
    with pytest.raises(OperationNotAllowed):
        await hass.config_entries.async_reload(entry.entry_id)
    before_scheduled = list(scheduled)
    before_calls = list(client.calls)
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, CONF_DEVICE_NAME: "Pending name"},
        title="Latest pending title",
    )
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()
    assert entry.options["status_interval"] == 15
    assert client.calls == before_calls
    assert scheduled == before_scheduled
    before_data = dict(entry.data)
    result = await reconfigure_address(entry, "11:22:33:44:55:66", "replacement")
    assert result["type"] == "form"
    assert result["errors"] == {"base": "failed_unload"}
    assert entry.data == before_data
    assert scheduled == before_scheduled
    assert er.async_get(hass).entities == original_entities
    assert (
        dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        == original_devices
    )
    payload = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert payload["entry"]["state"] == "failed_unload"
    assert payload["entry"]["restart_required"] is True
    # Release the fake transport for test teardown without changing Core's state.
    await shutdown()
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    assert await hass.config_entries.async_remove(entry.entry_id) == {
        "require_restart": True
    }
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_failed_unload")
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [False, True])
async def test_fresh_setup_dismisses_previous_unload_repair_only_on_success(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    timeout: bool,
) -> None:
    """A fresh Core lifecycle after restart clears the Repair only when loaded."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from custom_components.allpowers_ble.repairs import async_create_unload_failed_issue
    from homeassistant.helpers import issue_registry as ir

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    async_create_unload_failed_issue(hass, entry)
    issue_id = f"{entry.entry_id}_failed_unload"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    async def wait_ready(client: StatefulFakeClient, timeout: float) -> None:
        del client, timeout
        raise TimeoutError("Startup after restart still lacks telemetry")

    if timeout:
        monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    assert await hass.config_entries.async_setup(entry.entry_id) is not timeout
    await hass.async_block_till_done()
    if timeout:
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    else:
        assert entry.state is ConfigEntryState.LOADED
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_updates_during_suspended_unload_remain_pending(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    reconfigure_address: Callable[..., Awaitable[ConfigFlowResult]],
) -> None:
    """No client mutation or extra reload is allowed before a failing unload ends."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from homeassistant.helpers import issue_registry as ir

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = entry.runtime_data.client
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def unload_platforms(*args: Any) -> bool:
        del args
        entered.set()
        await finish.wait()
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload_platforms)
    scheduled: list[str] = []
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", scheduled.append)
    unload_task = hass.async_create_background_task(
        hass.config_entries.async_unload(entry.entry_id), "suspended unload"
    )
    await entered.wait()
    try:
        assert entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        before_calls = list(client.calls)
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
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_DEVICE_NAME: "Pending"},
            title="Pending title",
        )
        await hass.async_block_till_done(wait_background_tasks=False)
        assert client.calls == before_calls
        assert scheduled == []
        assert entry.options["status_interval"] == 15
        before_data = dict(entry.data)
        result = await reconfigure_address(entry, "11:22:33:44:55:66", "replacement")
        assert result["errors"] == {"base": "unload_in_progress"}
        assert entry.data == before_data
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"{entry.entry_id}_failed_unload"
            )
            is None
        )
    finally:
        finish.set()
        assert not await unload_task
    await hass.async_block_till_done()
    _assert_failed_unload_without_reload(entry, scheduled)
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_failed_unload")
        is not None
    )
    await entry.runtime_data.coordinator.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_entry", [False, True])
async def test_core_cleanup_failure_creates_repair_without_update_listener(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    remove_entry: bool,
) -> None:
    """Observe Core's final state after successful integration unload and cleanup error."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from homeassistant.helpers import issue_registry as ir

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    listener_count = len(entry.update_listeners)
    observed = []
    subscribe = entry.async_on_state_change

    def track_state_subscription(callback: Callable[..., Any]) -> Callable[[], None]:
        observed.append(callback)
        unsubscribe = subscribe(callback)

        def remove() -> None:
            unsubscribe()
            observed.remove(callback)

        return remove

    monkeypatch.setattr(entry, "async_on_state_change", track_state_subscription)

    def cleanup_failure() -> None:
        assert runtime.client.stopped
        raise HomeAssistantError("Injected Core unload callback failure")

    entry.async_on_unload(cleanup_failure)
    entry.async_on_unload(entry.add_update_listener(lambda *args: None))
    # Core processes callbacks in reverse order; explicitly remove the integration
    # update listener before the injected failure to reproduce the blind spot.
    integration_listeners = entry.update_listeners[:listener_count]

    def remove_integration_listeners() -> None:
        for listener in integration_listeners:
            entry.update_listeners.remove(listener)

    entry.async_on_unload(remove_integration_listeners)
    if remove_entry:
        result = await hass.config_entries.async_remove(entry.entry_id)
        assert result == {"require_restart": True}
        assert hass.config_entries.async_get_entry(entry.entry_id) is None
    else:
        assert not await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    assert observed == []
    assert entry.update_listeners == []
    assert entry.runtime_data is runtime
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"{entry.entry_id}_failed_unload"
    )
    if remove_entry:
        assert issue is None
    else:
        assert issue is not None
        assert issue.is_persistent
        assert not issue.is_fixable
        result = await hass.config_entries.async_remove(entry.entry_id)
        assert result == {"require_restart": True}
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"{entry.entry_id}_failed_unload"
            )
            is None
        )


@pytest.mark.asyncio
async def test_successful_unloads_release_final_state_observers(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Two successful unload cycles must not accumulate final-state observers."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    active = []
    subscribe = entry.async_on_state_change

    def track(callback: Callable[..., Any]) -> Callable[[], None]:
        active.append(callback)
        unsubscribe = subscribe(callback)

        def remove() -> None:
            unsubscribe()
            active.remove(callback)

        return remove

    monkeypatch.setattr(entry, "async_on_state_change", track)
    for _ in range(2):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert active == []
        assert bluetooth_callbacks == []
