"""Real Home Assistant lifecycle tests for unload."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble import diagnostics
from custom_components.allpowers_ble.config_flow import (
    AllpowersConfigFlow,
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_NAME,
    DOMAIN,
)


from tests.homeassistant.lifecycle_support import (
    reconfigure_address as _reconfigure_address,  # noqa: F401
    bluetooth_callbacks as _bluetooth_callbacks,  # noqa: F401
    StatefulFakeClient,
    _make_entry,
    reset_stateful_client,  # noqa: F401
    strict_reload_listener_contract,  # noqa: F401
)


pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["false", "platform_exception", "shutdown_exception"]
)
@pytest.mark.parametrize("trigger", ["manual", "update"])
async def test_failed_unload_is_terminal_and_updates_require_restart(
    hass,
    enable_custom_integrations,
    monkeypatch,
    bluetooth_callbacks,
    reconfigure_address,
    failure,
    trigger,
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

    def track_state_subscription(callback):
        state_subscriptions.append(callback)
        unsubscribe = subscribe(callback)

        def remove():
            unsubscribe()
            state_subscriptions.remove(callback)

        return remove

    monkeypatch.setattr(entry, "async_on_state_change", track_state_subscription)
    shutdown = runtime.coordinator.async_shutdown

    async def fail_platforms(*args):
        del args
        if failure == "platform_exception":
            raise HomeAssistantError("Injected platform unload error")
        return False

    async def fail_shutdown():
        raise HomeAssistantError("Injected coordinator shutdown error")

    if failure == "shutdown_exception":
        monkeypatch.setattr(runtime.coordinator, "async_shutdown", fail_shutdown)
    else:
        monkeypatch.setattr(
            hass.config_entries, "async_unload_platforms", fail_platforms
        )

    scheduled = []
    schedule_reload = hass.config_entries.async_schedule_reload

    def track_reload(entry_id):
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
    hass, enable_custom_integrations, monkeypatch, bluetooth_callbacks, timeout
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

    async def wait_ready(client, timeout):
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
    hass,
    enable_custom_integrations,
    monkeypatch,
    bluetooth_callbacks,
    reconfigure_address,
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

    async def unload_platforms(*args):
        del args
        entered.set()
        await finish.wait()
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload_platforms)
    scheduled = []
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
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    assert scheduled == []
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_failed_unload")
        is not None
    )
    await entry.runtime_data.coordinator.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_entry", [False, True])
async def test_core_cleanup_failure_creates_repair_without_update_listener(
    hass,
    enable_custom_integrations,
    monkeypatch,
    bluetooth_callbacks,
    remove_entry,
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

    def track_state_subscription(callback):
        observed.append(callback)
        unsubscribe = subscribe(callback)

        def remove():
            unsubscribe()
            observed.remove(callback)

        return remove

    monkeypatch.setattr(entry, "async_on_state_change", track_state_subscription)

    def cleanup_failure():
        assert runtime.client.stopped
        raise HomeAssistantError("Injected Core unload callback failure")

    entry.async_on_unload(cleanup_failure)
    entry.async_on_unload(entry.add_update_listener(lambda *args: None))
    # Core processes callbacks in reverse order; explicitly remove the integration
    # update listener before the injected failure to reproduce the blind spot.
    integration_listeners = entry.update_listeners[:listener_count]

    def remove_integration_listeners():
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
    hass, enable_custom_integrations, monkeypatch, bluetooth_callbacks
) -> None:
    """Two successful unload cycles must not accumulate final-state observers."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    active = []
    subscribe = entry.async_on_state_change

    def track(callback):
        active.append(callback)
        unsubscribe = subscribe(callback)

        def remove():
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


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_result", ["false", "exception"])
@pytest.mark.parametrize("setup_failure", ["error", "retry"])
async def test_failed_partial_cleanup_blocks_core_recovery(
    hass,
    enable_custom_integrations,
    monkeypatch,
    bluetooth_callbacks,
    cleanup_result,
    setup_failure,
) -> None:
    """Recoverable Core states must not restart incompletely unloaded platforms."""
    del enable_custom_integrations
    from datetime import UTC, datetime, timedelta
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    import custom_components.allpowers_ble.client as client_module
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
    from homeassistant.exceptions import ConfigEntryNotReady
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.helpers import entity_platform

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    forward = hass.config_entries.async_forward_entry_setups
    unload = hass.config_entries.async_unload_platforms
    forward_calls = []

    async def fail_forward(entry, platforms):
        del platforms
        forward_calls.append(entry.entry_id)
        await forward(entry, [Platform.SENSOR])
        if setup_failure == "retry":
            raise ConfigEntryNotReady("Injected platform setup retry")
        raise HomeAssistantError("Injected platform setup failure")

    async def fail_unload(entry, platforms):
        del entry, platforms
        if cleanup_result == "exception":
            raise HomeAssistantError("Injected partial cleanup failure")
        return False

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", fail_forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", fail_unload)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    expected_state = (
        ConfigEntryState.SETUP_RETRY
        if setup_failure == "retry" and cleanup_result == "false"
        else ConfigEntryState.SETUP_ERROR
    )
    assert entry.state is expected_state
    registry_records = {
        record.entity_id
        for record in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    assert registry_records
    platform_resources = [
        (platform, dict(platform.entities))
        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
    ]
    assert any(entities for _, entities in platform_resources)
    assert len(StatefulFakeClient.instances) == 1
    assert StatefulFakeClient.instances[0].stopped
    assert bluetooth_callbacks == []
    issue_id = f"{entry.entry_id}_failed_unload"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload)
    try:
        if expected_state is ConfigEntryState.SETUP_RETRY:
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
            async_fire_time_changed(hass, datetime.now(UTC) + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)
            assert entry.state is ConfigEntryState.SETUP_ERROR
            assert len(StatefulFakeClient.instances) == 1
        for _ in range(2):
            assert not await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert len(StatefulFakeClient.instances) == 1
            assert forward_calls == [entry.entry_id]
            assert not hasattr(entry, "runtime_data")
            assert bluetooth_callbacks == []
            assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
            assert {
                record.entity_id
                for record in er.async_entries_for_config_entry(
                    er.async_get(hass), entry.entry_id
                )
            } == registry_records
            assert [
                (platform, dict(platform.entities))
                for platform in entity_platform.async_get_platforms(hass, DOMAIN)
            ] == platform_resources
    finally:
        # The injected unload deliberately retained real sensor platform resources.
        assert await unload(entry, [Platform.SENSOR])
    assert await hass.config_entries.async_remove(entry.entry_id) == {
        "require_restart": False
    }
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.asyncio
async def test_strict_contract_rejects_old_reloading_helper(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Negative control: the real Core report path rejects the previous helper."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flow = AllpowersConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.context = {"source": "reconfigure", "entry_id": entry.entry_id}
    with pytest.raises(RuntimeError, match="has an update listener"):
        flow.async_update_reload_and_abort(entry)
